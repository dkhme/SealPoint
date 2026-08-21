#!/usr/bin/env python3
"""Build the overhead-against-state-size curve from several bench results.

RQ1 was a point. With runs at several presets it becomes a curve, and a curve
answers questions a point cannot: whether phase two is linear in the state, how
much of it is fixed cost that a larger state amortises, and how the interval at
which overhead crosses 3 percent moves with size.

Usage:
    size_curve.py OUT.json RESULT.json [RESULT.json ...]

Refuses to overwrite OUT.json, in line with the rest of this project: a result
file is evidence, and silently replacing evidence is how a measurement becomes
unreproducible.

Every column says whether it is measured or derived. The fits at the end are
ordinary least squares on however many points were supplied, and the script
says so rather than implying more confidence than two or three points carry.
"""
from __future__ import annotations

import json
import os
import sys

GIB = 1024.0 ** 3


def _fit(xs: list[float], ys: list[float]) -> dict:
    """Least-squares y = a*x + b, with the caveat count attached."""
    n = len(xs)
    if n < 2:
        return {"n": n, "note": "fewer than two points, no fit attempted"}
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0:
        return {"n": n, "note": "all points at the same size, no fit"}
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom
    b = my - a * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a * x + b)) ** 2 for x, y in zip(xs, ys))
    return {
        "n": n,
        "slope_ms_per_gib": a,
        "intercept_ms": b,
        "r_squared": (1.0 - ss_res / ss_tot) if ss_tot > 0 else None,
        "implied_rate_mib_per_s": (1024.0 / (a / 1000.0)) if a > 0 else None,
    }


def _row(path: str) -> dict:
    d = json.load(open(path))
    run = d["config"]
    an = d.get("analysis") or {}
    arms = an.get("arms") or {}
    sp = arms.get("sealpoint_async") or {}
    pl = arms.get("dcp_plain_async") or {}
    raw = (d.get("arms_raw") or {}).get("sealpoint_async") or {}

    snap = raw.get("snapshot_bytes") or []
    shards = raw.get("snapshot_shard_counts") or raw.get("snapshot_shards") or []
    curve = an.get("derived_interval_curve") or {}
    at300 = next((r for r in curve.get("rows", [])
                  if abs(r.get("interval_s", 0) - 300.0) < 1e-6), {})
    price = an.get("security_price") or {}
    price300 = next((r for r in price.get("rows", [])
                     if abs(r.get("interval_s", 0) - 300.0) < 1e-6), {})

    # Is the sealed arm's phase two a WHOLE phase two? It is timed by a single
    # drain() after the step loop, so it is complete only when the last commit
    # starts at the final step, which requires the step count to be an exact
    # multiple of the commit interval. Otherwise the drain measures whatever loop
    # remained and reports phase two short, and f high, because the contended
    # sample it keeps is the expensive sealing quarter. Recorded per row so the
    # grouping and the fit can both refuse to mix the two.
    # Two conditions, not one, and the second was learned the hard way from
    # rq1s. `drain` waits for at most ONE commit, so the exact-multiple rule
    # only guarantees that a request HAPPENS at the final step; it must also be
    # ACCEPTED there, or the drain measures an earlier commit's remainder. See
    # scripts/drain_integrity.py, which is the gate that owns this reasoning.
    steps = run.get("steps_per_arm")
    every = run.get("commit_every_steps")
    exact = bool(steps and every and steps % every == 0)
    contended = raw.get("step_contended") or []
    skipped = raw.get("skipped_in_flight") or 0
    last_contended = max((i + 1 for i, c in enumerate(contended) if c), default=0)
    final_accepted = (skipped == 0) or (last_contended < (steps or 0))
    complete = exact and final_accepted

    return {
        "file": os.path.basename(path),
        "preset": run["preset"],
        "parameters": run["parameters_total"],
        "steps": steps,
        "commit_every": every,
        "phase_two_complete": complete,
        "state_gib_measured": (snap[0] / GIB) if snap else None,
        "state_gib_expected": run.get("per_rank_state_gib_expected"),
        "shards": shards[0] if shards else None,
        "chunk_bytes": run.get("chunk_bytes"),
        "seal_workers": run.get("seal_workers"),
        "commits": raw.get("commits"),
        "skipped_in_flight": raw.get("skipped_in_flight"),
        "baseline_step_ms": an.get("baseline_step_ms"),
        "stall_ms": sp.get("stall_ms_mean"),
        "phase_two_ms": sp.get("phase_two_ms_mean"),
        "contention_factor": sp.get("contention_factor"),
        "contention_withheld": sp.get("contention_factor_withheld_because"),
        # Kept separately rather than folded into contention_factor. The harness
        # withholds f when commits were skipped, and that guard is right about
        # what it was written for: a run that did not achieve its requested
        # cadence cannot report a cadence-based overhead. But f is a per-step
        # ratio, not a cadence quantity, so the withheld value is still a
        # measurement. Reporting both lets the paper say which it used.
        "contention_factor_withheld_value":
            sp.get("contention_factor_unreliable_value"),
        "overhead_pct_at_300s": at300.get("async_overhead_pct"),
        "plain_overhead_pct_at_300s": at300.get("dcp_plain_overhead_pct"),
        "crossover_s_for_3pct": curve.get("interval_s_for_3pct_async"),
        "security_price_points_at_300s": price300.get("extra_points"),
        "plain_stall_ms": pl.get("stall_ms_mean"),
        "plain_phase_two_ms": pl.get("phase_two_ms_mean"),
    }


_AGG_FIELDS = ("baseline_step_ms", "stall_ms", "phase_two_ms",
               "contention_factor", "overhead_pct_at_300s",
               "crossover_s_for_3pct")


def _group(rows: list[dict]) -> list[dict]:
    """Collapse replicates of the SAME configuration into one point.

    The grouping key carries `chunk_bytes`, not just the preset, and that is
    deliberate. Two runs of 124m with byte-identical arguments are still not
    replicates if one predates the chunking fix: it uploads the state as one
    unsplit object where the other splits it into 1 GiB chunks, which moves
    phase two by more than a fifth. Averaging those together would hide a
    code-path difference inside a number whose only advertised variable is
    state size. Keying on the path makes such a mixture impossible to produce
    by accident: it shows up as two groups rather than one wrong one.
    """
    # commit_every is in the key as well, and for a reason worth stating. The
    # model's inputs (stall, phase two, f) are ASSUMED interval-independent, and
    # that assumption is what the 300 s validation run tests. Averaging runs at
    # different intervals into one point would hide the very comparison that
    # tests it. Keeping them apart makes their agreement visible evidence.
    buckets: dict[tuple, list[dict]] = {}
    for r in rows:
        key = (r["preset"], r["chunk_bytes"], r["phase_two_complete"],
               r["commit_every"])
        buckets.setdefault(key, []).append(r)
    out = []
    for (preset, chunk, complete, every), members in buckets.items():
        g = {
            "preset": preset,
            "chunk_bytes": chunk,
            "phase_two_complete": complete,
            "commit_every": every,
            "n_runs": len(members),
            "files": [m["file"] for m in members],
            "state_gib_measured": members[0]["state_gib_measured"],
            "shards": members[0]["shards"],
        }
        for f in _AGG_FIELDS:
            vals = [m[f] for m in members if m.get(f) is not None]
            if not vals:
                g[f] = None
                continue
            mean = sum(vals) / len(vals)
            g[f] = mean
            g[f + "_min"] = min(vals)
            g[f + "_max"] = max(vals)
            g[f + "_n"] = len(vals)
            g[f + "_spread_pct"] = (100.0 * (max(vals) - min(vals)) / mean
                                    if mean else None)

        # The contention factor over EVERY run, including those where the
        # harness withheld it because commits were skipped. Reported alongside
        # rather than instead of the accepted-only mean, because the two answer
        # different questions: the accepted-only mean respects the harness's
        # guard, and this one says what the guard cost in sample size. At
        # 18.07 GiB the withheld values bracket the accepted one, which is the
        # evidence that including them is not a way of choosing a nicer number.
        allf = [m["contention_factor"] if m.get("contention_factor") is not None
                else m.get("contention_factor_withheld_value")
                for m in members]
        allf = [v for v in allf if v is not None]
        if allf:
            g["contention_factor_incl_withheld"] = sum(allf) / len(allf)
            g["contention_factor_incl_withheld_min"] = min(allf)
            g["contention_factor_incl_withheld_max"] = max(allf)
            g["contention_factor_incl_withheld_n"] = len(allf)
            g["contention_factor_withheld_n"] = sum(
                1 for m in members if m.get("contention_withheld"))
        out.append(g)
    return sorted(out, key=lambda g: (g["state_gib_measured"] or 0.0,
                                      g["chunk_bytes"] or 0,
                                      g["phase_two_complete"],
                                      g["commit_every"] or 0))


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out_path, inputs = sys.argv[1], sys.argv[2:]
    if os.path.exists(out_path):
        print("REFUSING to overwrite {}".format(out_path))
        return 1

    rows = sorted((_row(p) for p in inputs),
                  key=lambda r: r["state_gib_measured"] or 0.0)
    groups = _group(rows)

    # Fit over every individual run rather than over the per-size means, so the
    # reported r2 reflects the scatter actually observed instead of the scatter
    # left after averaging it away. Runs on the unchunked path are excluded by
    # name, because the curve's independent variable is state size alone.
    # The gate is drain integrity, NOT whether the contention factor was
    # withheld. Those were conflated in the first version of this script, and it
    # silently dropped two verified 18.07 GiB runs: rq1s and rq1t skipped commits
    # under saturation, so the harness withheld their f, but their phase two is a
    # whole drain and their stall is five real snapshots. A run whose f is
    # unusable can still carry a usable phase two, and excluding it discards
    # measured data on a criterion that does not apply to the quantity fitted.
    usable = [r for r in rows
              if r["state_gib_measured"] and r["phase_two_ms"]
              and r["chunk_bytes"]
              and r["phase_two_complete"]]
    xs = [r["state_gib_measured"] for r in usable]

    fits = {
        "_what": ("ordinary least squares against measured per-rank state "
                  "size in GiB, over every CHUNKED run whose single drained "
                  "phase two is a WHOLE phase two by both drain-integrity "
                  "conditions; one point per run, not per size"),
        "_no_confidence_intervals": (
            "Per-size figures are the mean over n_runs with the observed "
            "range alongside. No confidence interval is reported: at three "
            "runs per size a normal-approximation interval would imply more "
            "than the data carries."),
        "phase_two": _fit(xs, [r["phase_two_ms"] for r in usable]),
        "stall": _fit(xs, [r["stall_ms"] for r in usable]),
    }
    excluded = [r["file"] for r in rows if r not in usable]
    if excluded:
        fits["_excluded"] = excluded
        fits["_excluded_why"] = (
            "no chunk_bytes (predates the chunking fix, so a different "
            "upload path); or the drained phase two is not whole, either "
            "because the step count is not an exact multiple of the commit "
            "interval or because the request at the final step was skipped "
            "while an earlier commit was still in flight, so the drain "
            "measured that earlier commit's remainder")

    print("{:<8} {:>9} {:>7} {:>10} {:>10} {:>9} {:>7} {:>9} {:>10}".format(
        "preset", "state GiB", "shards", "base ms", "stall ms", "phase2 s",
        "f", "ovh@300s", "3pct @ s"))
    for r in rows:
        print("{:<8} {:>9} {:>7} {:>10} {:>10} {:>9} {:>7} {:>9} {:>10}".format(
            r["preset"],
            "{:.2f}".format(r["state_gib_measured"] or 0),
            str(r["shards"]),
            "{:.2f}".format(r["baseline_step_ms"] or 0),
            "{:.0f}".format(r["stall_ms"] or 0),
            "{:.1f}".format((r["phase_two_ms"] or 0) / 1000.0),
            ("withheld" if r["contention_withheld"]
             else "{:.3f}".format(r["contention_factor"] or 0)),
            "{:.2f}%".format(r["overhead_pct_at_300s"] or 0),
            "{:.0f}".format(r["crossover_s_for_3pct"] or 0)))

    print()
    for name in ("phase_two", "stall"):
        f = fits[name]
        if "slope_ms_per_gib" in f:
            print("{}: {:.1f} ms per GiB plus {:.0f} ms fixed "
                  "(r2 {:.4f}, n={}, implied {:.0f} MiB/s)".format(
                      name, f["slope_ms_per_gib"], f["intercept_ms"],
                      f["r_squared"] or 0.0, f["n"],
                      f["implied_rate_mib_per_s"] or 0.0))
        else:
            print("{}: {}".format(name, f.get("note")))

    print()
    print("Per-configuration, replicates collapsed (mean, then observed range):")
    print("{:<8} {:>6} {:>5} {:>6} {:>7} {:>9} {:>19} {:>16} {:>18}".format(
        "preset", "chunk", "ph2", "every", "n runs", "state GiB", "phase2 s",
        "f", "3pct interval s"))
    for g in groups:
        def _mr(field, scale=1.0, fmt="{:.2f}"):
            if g.get(field) is None:
                return "n/a"
            if g.get(field + "_min") is None or g[field + "_n"] < 2:
                return fmt.format(g[field] / scale)
            return (fmt + " ({}" + fmt + "-" + fmt + ")").format(
                g[field] / scale, "", g[field + "_min"] / scale,
                g[field + "_max"] / scale)
        print("{:<8} {:>6} {:>5} {:>6} {:>7} {:>9.2f} {:>19} {:>16} {:>18}".format(
            g["preset"],
            "1GiB" if g["chunk_bytes"] else "none",
            "full" if g["phase_two_complete"] else "PART",
            g["commit_every"],
            g["n_runs"],
            g["state_gib_measured"] or 0.0,
            _mr("phase_two_ms", 1000.0),
            _mr("contention_factor", 1.0, "{:.3f}"),
            _mr("crossover_s_for_3pct", 1.0, "{:.0f}")))

    json.dump({"rows": rows, "groups": groups, "fits": fits,
               "inputs": [os.path.basename(p) for p in inputs]},
              open(out_path, "w"), indent=1, sort_keys=True)
    print("\nwrote {}".format(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
