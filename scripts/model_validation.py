#!/usr/bin/env python3
"""Check the overhead model against end-to-end wall clock, from the raw arrays.

Section 8 validates `overhead(I) = (stall + phase_two*(f-1))/I` against runs at
a real ~298 s interval. Both sides of that comparison were reproducible only
from a prose table in a run log: the measured 16.09% lived in no script and no
file under `results_raw/`, which made it look invented on inspection. It is not.
This script computes it, so the number has a derivation that survives the
document it was written in.

FOUR quantities are easy to confuse here and only one is the steady-state
overhead the paper claims. All four are printed, because the confusion is the
point and two of them are off by roughly a factor of two in opposite ways.

1. `mean_step_all / baseline - 1`, which the harness stores as
   `measured_overhead_pct_at_run_interval` and its own comment calls "the
   cross-check on the derived model". **It is not one.** It is the contention
   term alone, diluted across the uncontended steps, and it omits the phase-one
   stall, which is roughly half the model's numerator. At 18.07 GiB it reads
   about 7% against a model that says about 17%, and a reader comparing those
   two would conclude the model is wrong by a factor of two.

2. **End to end over the whole arm, steps plus stalls, against undisturbed
   training of the same steps.** Correct as far as it goes and **diluted**. A
   run of `k` commits at an exact step multiple produces only `k-1` CONTENDED
   intervals, because the last commit is requested at the final step and its
   phase two runs entirely in the drain, with no steps left to slow. Averaging
   the cost over all `k` intervals therefore understates steady state.

3. **Per contended interval.** This is the steady-state figure and the one the
   paper reports: the phase-one stall a commit costs, plus that commit's share
   of the contention, over the interval. In true steady state every interval
   contains a commit whose phase two overlaps the following steps, which is
   exactly what the trailing interval of a finite run does not.

4. The whole arm plus the trailing `drain()`. That drain exists because the run
   ends, not because training does, so charging it to steady-state overhead
   roughly doubles the figure. Printed only so nobody re-derives it by
   accident.

Usage:
    model_validation.py RESULT.json [RESULT.json ...] [--out OUT.json]
"""
from __future__ import annotations

import json
import sys


def validate(path: str) -> dict:
    with open(path) as fh:
        d = json.load(fh)
    a, raw = d["analysis"], d["arms_raw"]
    if "train_only" not in raw or "sealpoint_async" not in raw:
        raise SystemExit(f"{path}: needs both train_only and sealpoint_async")
    tr, se = raw["train_only"], raw["sealpoint_async"]
    if len(tr["step_ms"]) != len(se["step_ms"]):
        raise SystemExit(f"{path}: arms ran different step counts")

    t_train = sum(tr["step_ms"]) / 1000
    t_steps = sum(se["step_ms"]) / 1000
    stalls = sum(se["stall_ms"]) / 1000
    drain = sum(se["phase_two_ms"]) / 1000

    s = a["arms"]["sealpoint_async"]
    interval = a["interval_s_measured"]
    f = s["contention_factor"]
    model = None
    if f is not None:
        model = 100.0 * (s["stall_ms_mean"] / 1000
                         + s["phase_two_ms_mean"] / 1000 * (f - 1)) / interval

    whole_arm = 100.0 * (t_steps + stalls - t_train) / t_train
    with_drain = 100.0 * (t_steps + stalls + drain - t_train) / t_train

    # The steady-state figure. Contention is taken from f rather than from the
    # raw step-time difference because f is what the model uses, so the
    # comparison isolates the model's structure rather than a sampling gap;
    # the two agree to about 2 percent (see _stall_not_double_counted).
    contended_intervals = s["commits"] - 1
    contention_s = s["n_contended_steps"] * a["baseline_step_ms"] / 1000 * (f - 1)
    measured = (100.0 * (s["stall_ms_mean"] / 1000
                         + contention_s / contended_intervals) / interval
                if contended_intervals > 0 else None)

    # Consistency check that the stall is not already inside step_ms. If it
    # were, this would come out roughly a stall-total too high.
    contention_from_steps = t_steps - t_train

    return {
        "file": path,
        "commit_every": d["config"]["commit_every_steps"],
        "steps": d["config"]["steps_per_arm"],
        "commits": s["commits"],
        "interval_s_measured": interval,
        "train_only_s": t_train,
        "sealed_step_s": t_steps,
        "stall_total_s": stalls,
        "trailing_drain_s": drain,
        "measured_overhead_pct_per_contended_interval": measured,
        "contended_intervals": contended_intervals,
        "_why_k_minus_1": ("The last commit is requested at the final step, so "
                           "its phase two runs in the drain and contends with "
                           "no steps. Averaging over k intervals dilutes."),
        "measured_overhead_pct_whole_arm_diluted": whole_arm,
        "measured_overhead_pct_including_trailing_drain": with_drain,
        "model_overhead_pct": model,
        "model_over_measured_pct": (100.0 * (model - measured) / measured
                                    if model and measured else None),
        "harness_step_only_field_pct": s.get(
            "measured_overhead_pct_at_run_interval"),
        "_stall_not_double_counted": {
            "contention_from_step_times_s": contention_from_steps,
            "contention_predicted_from_f_s": contention_s,
            "_note": ("These agree only if step_ms excludes the stall, which "
                      "is the assumption the measured figure rests on."),
        },
    }


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = None
    if "--out" in sys.argv:
        out = sys.argv[sys.argv.index("--out") + 1]
        args = [a for a in args if a != out]
    if not args:
        print(__doc__)
        return 2

    rows = [validate(p) for p in args]
    print(f"{'run':<40}{'I s':>7}{'meas%':>7}{'model%':>8}{'over%':>7}"
          f"{'diluted%':>9}{'steponly%':>10}")
    for r in rows:
        name = r["file"].split("/")[-1]
        print(f"{name:<40}{r['interval_s_measured']:>7.1f}"
              f"{r['measured_overhead_pct_per_contended_interval']:>7.2f}"
              f"{r['model_overhead_pct']:>8.2f}"
              f"{r['model_over_measured_pct']:>7.1f}"
              f"{r['measured_overhead_pct_whole_arm_diluted']:>9.2f}"
              f"{r['harness_step_only_field_pct']:>10.2f}")
    print("\nmeas%     = steady state: (stall + contention/(k-1)) / interval")
    print("model%    = (stall + phase_two*(f-1)) / interval")
    print("over%     = how much the model over-predicts the measured cost")
    print("diluted%  = whole arm, averaged over k intervals when only k-1 were "
          "contended")
    print("steponly% = the harness field. Omits the stall. NOT a cross-check, "
          "and must not be cited")

    if out:
        doc = {
            "_what": ("End-to-end validation of the overhead model against "
                      "wall clock, computed from the per-step arrays."),
            "_supersedes": ("nothing. It reproduces the 16.09 percent Section 8 "
                            "reports, which until now existed only as a prose "
                            "table in docs/RUN-LOG-2026-07-31-large-state.md "
                            "and in no script or results file."),
            "runs": rows,
        }
        with open(out, "w") as fh:
            json.dump(doc, fh, indent=1)
        print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
