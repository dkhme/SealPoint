#!/usr/bin/env python3
"""Where inside phase two does the commit actually interfere with training?

The overhead model treats interference as a single contention factor f, the mean
step time while a commit is in flight over the mean while none is. That is the
correct average, but it says nothing about the SHAPE, and the shape turns out to
be strongly non-uniform: interference is concentrated in the sealing burst at the
start of phase two, where a worker pool saturates the CPUs, and nearly absent
through the upload that follows, which is network bound and leaves the CPUs idle.

Two things follow, and both matter.

First, it explains why a truncated contended window biases f UPWARD. A drain that
only observes the first part of phase two samples the expensive quarter and
misses the cheap three, so it reports a contention factor higher than the true
one. That is the second half of the partial-drain defect recorded in
docs/RUN-LOG-2026-07-31-large-state.md: the defect biases phase two low AND f
high, and the two errors partly cancel in (stall + phase_two*(f-1))/I, which is
why the published overhead was wrong by less than either input.

Second, it locates where the remaining engineering value is. If almost all the
interference is paid in the sealing quarter, then the measured 2.27x available
from writing ciphertext into a shared block instead of piping it back
(results_raw/seal_pool_cost_gcp.json) attacks the dominant overhead term rather
than merely shortening phase two.

Usage:
    contention_shape.py RESULT.json [RESULT.json ...]

Reports per-commit and pooled quartiles of the contended window, the true f, and
the f a truncated observer would have computed. Reads only fields the harness
already records, so it costs no instance time and can be run on any past result.
"""
from __future__ import annotations

import json
import statistics
import sys

# A contended window shorter than this is a fragment rather than a commit, most
# often the tail of one that outlived the step loop. Counting it would mix a
# partial observation into the shape being measured.
MIN_RUN = 20
TRUNC_AT = 200          # what an observer seeing only the window's start reports


def _windows(ms: list[float], contended: list[bool]) -> list[list[float]]:
    runs, cur = [], []
    for m, c in zip(ms, contended):
        if c:
            cur.append(m)
        else:
            if len(cur) >= MIN_RUN:
                runs.append(cur)
            cur = []
    if len(cur) >= MIN_RUN:
        runs.append(cur)
    return runs


def _report(path: str) -> dict | None:
    d = json.load(open(path))
    raw = (d.get("arms_raw") or {}).get("sealpoint_async")
    if not raw or not raw.get("step_contended"):
        print(f"{path}: no sealed arm with contention flags, skipped")
        return None
    ms, cont = raw["step_ms"], raw["step_contended"]
    runs = _windows(ms, cont)
    unc = [m for m, c in zip(ms, cont) if not c]
    if not runs or not unc:
        print(f"{path}: no usable contended or uncontended steps, skipped")
        return None

    # A saturated cadence merges commits into one continuous contended block, and
    # quartiles of a merged block average the sealing bursts of several commits
    # together with their uploads, which flattens exactly the shape being
    # measured. Detect it rather than reporting a flat curve as a result: the
    # 1.5b run at a 400-step interval has phase two 213 s against a 205 s
    # interval and yields ONE window for five commits.
    commits = raw.get("commits") or 0
    merged = commits > 0 and len(runs) < commits - 1
    if merged:
        print(f"\n=== {path.split('/')[-1]}: CONFOUNDED, not reported")
        print(f"  {commits} commits produced only {len(runs)} contended "
              f"window(s), so the cadence is saturated and windows have merged.")
        print("  Quartiles of a merged window average sealing against upload "
              "across commits and would read as flat.")
        print("  Re-measure at an interval longer than phase two.")
        return None
    base = statistics.fmean(unc)
    allc = [x for r in runs for x in r]

    quartiles = []
    for r in runs:
        n = len(r) // 4
        if n == 0:
            continue
        quartiles.append([statistics.fmean(r[i * n:(i + 1) * n])
                          for i in range(4)])
    pooled = [statistics.fmean([q[i] for q in quartiles]) for i in range(4)] \
        if quartiles else []

    trunc = [x for r in runs for x in r[:TRUNC_AT]]
    out = {
        "file": path.split("/")[-1],
        "state_gib": (d["analysis"]["arms"]["sealpoint_async"]
                      .get("snapshot_gib_measured")),
        "windows": [len(r) for r in runs],
        "uncontended_ms": base,
        "f_true": statistics.fmean(allc) / base,
        "f_if_truncated_at_%d" % TRUNC_AT: statistics.fmean(trunc) / base,
        "quartile_means_ms": pooled,
        "quartile_excess_over_baseline_pct": [100.0 * (q - base) / base
                                              for q in pooled],
    }
    print(f"\n=== {out['file']}  ({out['state_gib']:.2f} GiB)")
    print(f"  contended windows: {out['windows']}")
    print(f"  uncontended step: {base:.2f} ms")
    if pooled:
        print("  quartiles of the contended window, and excess over baseline:")
        for i, q in enumerate(pooled, 1):
            print(f"    Q{i}: {q:7.2f} ms  {100.0 * (q - base) / base:+6.1f}%")
    print(f"  f true {out['f_true']:.3f}, "
          f"f if only the first {TRUNC_AT} steps were seen "
          f"{out['f_if_truncated_at_%d' % TRUNC_AT]:.3f}")
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    rows = [r for r in (_report(p) for p in sys.argv[1:]) if r]
    if len(rows) > 1:
        print("\n=== across sizes")
        print(f"{'GiB':>7} {'Q1 excess':>10} {'Q4 excess':>10} {'f true':>8} "
              f"{'f trunc':>8}")
        for r in sorted(rows, key=lambda x: x["state_gib"] or 0):
            ex = r["quartile_excess_over_baseline_pct"]
            print(f"{r['state_gib']:7.2f} {ex[0]:9.1f}% {ex[3]:9.1f}% "
                  f"{r['f_true']:8.3f} "
                  f"{r['f_if_truncated_at_%d' % TRUNC_AT]:8.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
