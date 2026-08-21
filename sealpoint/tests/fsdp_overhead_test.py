"""Tests for the RQ1 overhead analysis.

The arms themselves need FSDP and a rank set, so they are exercised by the
pre-flight run rather than here. What is worth unit-testing is `analyse`,
because it is the function that turns measurements into the number the paper
quotes, and because it is the place where a derived value could be mistaken
for a measured one.
"""

import inspect

from ..bench.fsdp_overhead import _print_report, analyse, main


def _arms(*, base_ms, stall_ms, phase2_ms, contended_ms, n_contended=24,
          n_uncontended=16, commits=4, skipped=0):
    """Synthetic arms with known inputs, so the model's output is predictable."""
    steps = [base_ms] * (n_contended + n_uncontended)
    flags = [True] * n_contended + [False] * n_uncontended
    async_steps = [contended_ms] * n_contended + [base_ms] * n_uncontended
    return {
        "train_only": {"step_ms": steps, "step_contended": [False] * len(steps),
                       "stall_ms": [], "phase_two_ms": [], "commits": 0,
                       "skipped_in_flight": 0},
        "sealpoint_async": {
            "step_ms": async_steps, "step_contended": flags,
            "stall_ms": [stall_ms] * commits,
            "phase_two_ms": [phase2_ms] * commits,
            "commits": commits, "skipped_in_flight": skipped},
    }


def test_the_derived_curve_is_labelled_as_derived():
    """A reader must not be able to mistake the curve for a measurement.

    Every other bench in this tree carries the same warning on its derived
    block; the curve here is the one a reviewer is most likely to quote,
    because it contains the paper's headline interval.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0), 10.0, [300.0], caveats)
    curve = out["derived_interval_curve"]
    assert "DERIVED, NOT MEASURED" in curve["_warning"]
    assert "model_async" in curve and "model_sync" in curve
    # The measured inputs travel with the derived output, so the derivation
    # can be checked by hand.
    assert curve["inputs"]["contention_factor"] is not None


def test_the_model_matches_hand_arithmetic():
    """overhead(I) = (stall + phase_two*(f-1))/I, checked by hand.

    base 100 ms, contended 120 ms so f = 1.2; stall 50 ms; phase two 1000 ms.
    numerator = 50 + 1000*0.2 = 250 ms. At a 300 s interval that is
    250/300000 = 0.0833%.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0), 10.0, [300.0], caveats)
    row = out["derived_interval_curve"]["rows"][0]
    assert abs(row["async_overhead_pct"] - (250.0 / 300000.0 * 100)) < 1e-9
    assert abs(out["arms"]["sealpoint_async"]["contention_factor"] - 1.2) < 1e-9


def test_free_asynchrony_costs_only_the_stall():
    """When f is 1 the background commit is invisible to training.

    This is the boundary the sync-versus-async ablation turns on: if the
    contention factor is 1, moving phase two off the training thread removes
    its cost entirely and only the phase-one stall remains.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=9999.0,
                        contended_ms=100.0), 10.0, [300.0], caveats)
    row = out["derived_interval_curve"]["rows"][0]
    # phase_two drops out of the numerator entirely.
    assert abs(row["async_overhead_pct"] - (50.0 / 300000.0 * 100)) < 1e-9


def test_the_three_percent_crossover_is_reported():
    """RQ1 asks a yes-or-no question at 3%, so the crossover is computed.

    numerator 250 ms at 3% implies an interval of 250/0.03 = 8333 ms.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0), 10.0, [300.0], caveats)
    got = out["derived_interval_curve"]["interval_s_for_3pct_async"]
    assert abs(got - 8.3333333) < 1e-4


def test_no_contended_step_means_no_curve_and_a_caveat():
    """Without an overlapping step the contention factor is unmeasured.

    Emitting a curve anyway would mean assuming f, and assuming the very
    quantity that decides whether asynchrony helps is how an overhead figure
    becomes wishful. The refusal must be explicit.
    """
    caveats = []
    arms = _arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                 contended_ms=100.0, n_contended=0)
    out = analyse(arms, 10.0, [300.0], caveats)
    assert out["derived_interval_curve"]["rows"] == []
    assert any("no measured inputs" in c for c in caveats)


def test_skipped_commits_are_surfaced_as_a_caveat():
    """A cadence the system cannot sustain must not pass silently."""
    caveats = []
    arms = _arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                 contended_ms=120.0, commits=2, skipped=7)
    analyse(arms, 10.0, [300.0], caveats)
    assert any("skipped 7 commit" in c for c in caveats)


def test_contended_and_uncontended_steps_are_reported_separately():
    """The mean over all steps is a function of the interval, not the machine.

    Reporting only the pooled mean would let a longer interval look like a
    faster system, since most steps would be uncontended. Both means are
    therefore recorded.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0), 10.0, [300.0], caveats)
    e = out["arms"]["sealpoint_async"]
    assert abs(e["mean_step_contended_ms"] - 120.0) < 1e-9
    assert abs(e["mean_step_uncontended_ms"] - 100.0) < 1e-9
    assert e["n_contended_steps"] == 24


def test_contention_factor_is_withheld_when_commits_are_skipped():
    """The guard that the 96 percent error argues for.

    A run with a commit permanently in flight samples its contended steps
    under permanent contention rather than at the requested cadence. That is
    not a measurement of the requested cadence, and the derived curve is built
    from it, so withholding the measured overhead while still publishing the
    contention factor would replace a withheld number with a derived number
    resting on the same samples.

    Real numbers from the run this guard comes from: three contended samples,
    one of them 1933 ms, gave f = 12.56 where 626 samples of the same
    configuration gave 1.33.
    """
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=1200.0, skipped=2), 10.0, [300.0],
                  caveats)
    arm = out["arms"]["sealpoint_async"]
    assert arm["contention_factor"] is None
    assert "skipped" in arm["contention_factor_withheld_because"]
    # The value is still recorded, so a reader can see what was rejected.
    assert abs(arm["contention_factor_unreliable_value"] - 12.0) < 1e-9


def test_contention_factor_is_withheld_on_a_thin_sample():
    """Twenty contended steps is a floor, not a statistical claim: below it a
    single outlier dominates the mean."""
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0, n_contended=3), 10.0, [300.0],
                  caveats)
    arm = out["arms"]["sealpoint_async"]
    assert arm["contention_factor"] is None
    assert "contended step" in arm["contention_factor_withheld_because"]


def test_a_healthy_sample_still_reports_the_factor():
    """The guard must not swallow a legitimate run."""
    caveats = []
    out = analyse(_arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                        contended_ms=120.0, n_contended=600), 10.0, [300.0],
                  caveats)
    arm = out["arms"]["sealpoint_async"]
    assert abs(arm["contention_factor"] - 1.2) < 1e-9
    assert "contention_factor_withheld_because" not in arm


# ---------------------------------------------------------------------------
# The report must never be able to destroy a run.
#
# These two tests exist because it could. `_print_report` ran BEFORE the result
# JSON was written, and it raises on any arm set that leaves baseline_step_ms
# None, which is every arm set with no train_only arm. The combination silently
# converted a cosmetic formatting bug into total data loss on a run that had
# already finished, and it would have surfaced only on the day someone ran a
# new arm combination on a paid instance.
# ---------------------------------------------------------------------------

def _report_data(arms, interval_s=0.0):
    """A `data` document shaped exactly as `main` builds it."""
    return {
        "config": {"preset": "1.5b", "parameters_total": 1_620_000_000,
                   "layers": 28, "hidden": 2048, "world_size": 1,
                   "device": "cuda", "per_rank_state_gib_expected": 18.07,
                   "bytes_per_param_assumed": 12, "store": "gcs",
                   "anchor_realization": "ccf"},
        "analysis": analyse(arms, interval_s, [300.0], []),
        "caveats": [],
    }


def test_the_report_survives_an_arm_set_with_no_train_only_arm():
    """`--arms sealpoint_async` on its own. analyse leaves baseline_step_ms
    None, and formatting None with :.2f used to raise TypeError."""
    arms = _arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                 contended_ms=120.0, n_contended=600)
    del arms["train_only"]
    data = _report_data(arms)
    assert data["analysis"]["baseline_step_ms"] is None
    _print_report(data)          # must not raise


def test_the_report_survives_an_arm_set_with_no_sealed_arm():
    """The other half: train_only plus a synchronous rung, which is what the
    plaintext-DCP floor runs. No contention factor and no phase two."""
    arms = _arms(base_ms=100.0, stall_ms=50.0, phase2_ms=1000.0,
                 contended_ms=120.0, n_contended=600)
    arms = {"train_only": arms["train_only"],
            "dcp_plain": {"step_ms": arms["train_only"]["step_ms"],
                          "step_contended": arms["train_only"]["step_contended"],
                          "stall_ms": [9000.0] * 5, "phase_two_ms": [],
                          "commits": 5, "skipped_in_flight": 0,
                          "snapshot_bytes": [], "snapshot_shards": []}}
    _print_report(_report_data(arms))     # must not raise


def test_the_result_is_written_before_the_report_is_printed():
    """The ordering invariant itself, asserted against the source, because it
    is the thing that turns a report bug into a lost run and nothing else in
    the file records it."""
    src = inspect.getsource(main)
    assert "json.dump(data" in src and "_print_report(data)" in src
    assert src.index("json.dump(data") < src.index("_print_report(data)"), (
        "_print_report must run AFTER the JSON is on disk, or a formatting "
        "error discards a completed run")
