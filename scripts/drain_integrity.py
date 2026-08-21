#!/usr/bin/env python3
"""Decide whether a bench run's phase-two sample is a WHOLE phase two.

The sealed asynchronous arm records exactly one phase-two duration per run: the
single `sched.drain()` after the step loop ends (`fsdp_overhead.py:515-518`). So
that one number is a complete phase two only under conditions on the run, and a
run that violates them reports phase two SHORT and the contention factor HIGH,
both in the direction that flatters the system. Two conditions, found the hard
way and in this order:

1. `steps % commit_every == 0`. Otherwise the last commit begins before the loop
   ends, the drain measures only whatever remained of it, and the truncated
   contended window over-samples the sealing burst where interference
   concentrates. This is the defect that shipped in the first size curve: 15.0 s
   recorded where a whole measurement is 25.0 s.

2. The request at the final step must be ACCEPTED, not skipped. `CommitScheduler`
   runs one commit at a time (`async_commit.py:144`) and `drain` waits for at most
   one handle (`async_commit.py:178`), so if the final request raises
   CommitInFlight the drain measures an EARLIER commit's remainder instead. The
   exact-multiple rule does not prevent this, because what matters is not that a
   request happens at the last step but that it is accepted there.

Condition 2 is decidable from what the bench records. `skipped_in_flight == 0`
proves every request was accepted, including the last. If any request was skipped,
require the last contended step to fall strictly before the final step: the
`contended` flag is sampled before each step from `sched.in_flight`, so a
contended flag at the final step means a commit was still running when the final
request arrived, and a clear final step means nothing was.

Usage:
    drain_integrity.py RESULT.json [RESULT.json ...]

Exit status is 1 if any run fails, so this can gate a rebuild of the curve.
Runs with no sealed asynchronous arm are reported as not applicable and do not
fail the gate.
"""
from __future__ import annotations

import json
import os
import sys


def verdict(path: str) -> dict:
    d = json.load(open(path))
    cfg = d.get("config") or {}
    raw = (d.get("arms_raw") or {}).get("sealpoint_async") or {}
    arm = ((d.get("analysis") or {}).get("arms") or {}).get("sealpoint_async") or {}

    if not raw:
        return {"file": os.path.basename(path), "applicable": False,
                "reason": "no sealpoint_async arm in this run"}

    steps = cfg.get("steps_per_arm")
    every = cfg.get("commit_every_steps")
    contended = raw.get("step_contended") or []
    skipped = raw.get("skipped_in_flight") or 0
    commits = raw.get("commits") or 0
    p2 = raw.get("phase_two_ms") or []

    exact = bool(steps and every and steps % every == 0)
    last_contended = max((i + 1 for i, c in enumerate(contended) if c), default=0)
    final_clear = last_contended < (steps or 0)
    accepted = (skipped == 0) or final_clear

    fails = []
    if not exact:
        fails.append(
            f"{steps} steps is not a multiple of {every}, so the last commit "
            f"began {steps % every if steps and every else '?'} steps before the "
            f"loop ended and the drain measured only its tail")
    if not accepted:
        fails.append(
            f"{skipped} request(s) were skipped and the contended flag is still "
            f"set at the final step, so a commit was in flight when the final "
            f"request arrived: the drain measured an earlier commit's remainder")
    if len(p2) != 1:
        fails.append(f"expected exactly one phase-two sample from the drain, "
                     f"found {len(p2)}")

    return {
        "file": os.path.basename(path),
        "applicable": True,
        "preset": cfg.get("preset"),
        "steps": steps,
        "commit_every": every,
        "commits": commits,
        "skipped_in_flight": skipped,
        "last_contended_step": last_contended,
        "exact_multiple": exact,
        "final_request_accepted": accepted,
        "phase_two_samples": len(p2),
        "phase_two_ms": p2[0] if len(p2) == 1 else None,
        "contention_factor": arm.get("contention_factor"),
        "contention_withheld_because":
            arm.get("contention_factor_withheld_because"),
        "pass": not fails,
        "failures": fails,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2

    results = [verdict(p) for p in sys.argv[1:]]
    bad = 0

    print(f"{'file':<44}{'every':>6}{'cmts':>5}{'skip':>5}"
          f"{'lastC':>7}{'steps':>7}{'phase2 s':>10}  verdict")
    for r in results:
        if not r["applicable"]:
            print(f"{r['file']:<44}{'':>6}{'':>5}{'':>5}{'':>7}{'':>7}"
                  f"{'':>10}  not applicable: {r['reason']}")
            continue
        p2 = f"{r['phase_two_ms']/1000:.2f}" if r["phase_two_ms"] else "-"
        mark = "WHOLE" if r["pass"] else "PARTIAL"
        print(f"{r['file']:<44}{r['commit_every']:>6}{r['commits']:>5}"
              f"{r['skipped_in_flight']:>5}{r['last_contended_step']:>7}"
              f"{r['steps']:>7}{p2:>10}  {mark}")
        for f in r["failures"]:
            print(f"{'':<44}  ! {f}")
            bad += 1
        if r["pass"] and r["skipped_in_flight"]:
            # Worth saying out loud: this run is safe but is NOT a clean
            # replicate of a run that skipped nothing, because the cadence it
            # actually achieved is not the cadence it was asked for.
            print(f"{'':<44}  note: {r['skipped_in_flight']} skipped "
                  f"request(s), so the achieved cadence is coarser than the "
                  f"requested one and the harness withholds f")

    print()
    ok = sum(1 for r in results if r.get("pass"))
    na = sum(1 for r in results if not r["applicable"])
    print(f"{ok} whole, {len(results) - ok - na} partial, {na} not applicable")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
