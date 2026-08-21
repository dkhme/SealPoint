#!/usr/bin/env python3
"""Measure the unsealing rates that RQ2's recovery arithmetic assumes.

Why this exists
---------------
`results_raw/rq2_recovery_ratio_derived.json` composes measured rates into a
recovery time. Every rate in it is measured on the a3 except one: the pool
speedup applied to unsealing, which was measured for SEALING, locally, and
carried over. That single derived input decides the difference between the
34 to 40 percent figure and the 14 to 18 percent figure, so it is the one
number in RQ2 most worth measuring rather than assuming.

This script measures the real path. It calls `recovery._unseal_all`, the
same helper `recovery.recover` calls, with `workers=1` and then with a pool,
so what it times is the code that ships and not a synthetic loop.

Two sizes, not one
------------------
A pool costs a few hundred milliseconds to start, and recovery creates its
pool per incarnation rather than per job, so that cost is charged to the
recovery. Timing one size cannot separate the fixed cost from the marginal
rate, and a single small size would understate the speedup at the paper's
21 GiB while a single large size would hide the startup a small recovery
pays. Measuring two sizes lets both terms be reported.

The 21 GiB projection this prints is arithmetic, is labelled as such, and
assumes the marginal rate holds. State it that way in the paper.

Usage (on the instance, inside the trust domain):
    python3 scripts/provision/63_unseal_rates.py --out ~/unseal_rates.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from sealpoint.crypto import Sealer  # noqa: E402
from sealpoint.manifest import ShardEntry  # noqa: E402
from sealpoint.recovery import _unseal_all  # noqa: E402
from sealpoint.sealpool import SealPool  # noqa: E402

JOB = "job-unseal-rates"
MIB = 1024 * 1024


def _make_sealed(sealer: Sealer, total_mib: int, shard_mib: int, step: int):
    """Seal a payload, in parallel so setup does not dominate the run."""
    n = total_mib // shard_mib
    shards = [os.urandom(shard_mib * MIB) for _ in range(n)]
    with SealPool(sealer, workers=min(16, os.cpu_count() or 1),
                  job_key=K_J) as pool:
        ct = pool.seal_all(step, shards)
    entries = [ShardEntry(name=f"shard{i}.sealed", index=i,
                          size=len(shards[i]), digest_hex="00" * 32)
               for i in range(n)]
    plain_bytes = sum(len(s) for s in shards)
    del shards
    return entries, ct, plain_bytes


def _time_unseal(sealer, entries, ct, step, workers, reps):
    """Wall time of the shipped unseal path, repeated."""
    times = []
    for _ in range(reps):
        t0 = time.perf_counter()
        out = _unseal_all(sealer, K_J, step, entries, ct, workers)
        times.append(time.perf_counter() - t0)
        assert len(out) == len(entries)
        del out
    return times


K_J = bytes(range(32))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes-mib", default="2048,8192",
                    help="comma-separated payload sizes")
    ap.add_argument("--shard-mib", type=int, default=64)
    ap.add_argument("--workers", type=int, default=0,
                    help="0 means min(16, cpu_count)")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--project-gib", type=float, default=21.0)
    ap.add_argument("--out", default="unseal_rates.json")
    args = ap.parse_args()

    if os.path.exists(args.out):
        print(f"refusing to overwrite {args.out}", file=sys.stderr)
        return 2

    workers = args.workers or min(16, os.cpu_count() or 1)
    sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
    sizes = [int(x) for x in args.sizes_mib.split(",")]

    # Force the pooled branch regardless of size so the two arms differ in
    # exactly one variable. Recovery's own threshold is a deployment
    # heuristic, not part of what is being measured here.
    import sealpoint.recovery as _rec
    original_threshold = _rec._POOL_MIN_BYTES
    _rec._POOL_MIN_BYTES = 1

    rows = []
    try:
        for total_mib in sizes:
            step = 1000 + total_mib
            print(f"sealing {total_mib} MiB in {args.shard_mib} MiB shards ...",
                  flush=True)
            entries, ct, plain_bytes = _make_sealed(
                sealer, total_mib, args.shard_mib, step)
            plain_mib = plain_bytes / MIB

            serial = _time_unseal(sealer, entries, ct, step, 1, args.reps)
            pooled = _time_unseal(sealer, entries, ct, step, workers,
                                  args.reps)

            row = {
                "payload_mib": total_mib,
                "plaintext_mib": plain_mib,
                "shards": len(entries),
                "shard_mib": args.shard_mib,
                "serial_s": statistics.median(serial),
                "pooled_s": statistics.median(pooled),
                "serial_all_s": serial,
                "pooled_all_s": pooled,
                "serial_mib_s": plain_mib / statistics.median(serial),
                "pooled_mib_s": plain_mib / statistics.median(pooled),
                "speedup": statistics.median(serial) / statistics.median(
                    pooled),
            }
            rows.append(row)
            print(f"  {total_mib} MiB: serial {row['serial_mib_s']:.1f} MiB/s,"
                  f" pooled {row['pooled_mib_s']:.1f} MiB/s,"
                  f" speedup {row['speedup']:.2f}x", flush=True)
            del entries, ct
    finally:
        _rec._POOL_MIN_BYTES = original_threshold

    out: dict = {
        "what": "Unsealing rates on the shipped recovery path "
                "(recovery._unseal_all), serial against pooled.",
        "why": "RQ2's recovery arithmetic used a pool speedup measured for "
               "SEALING, locally, as a stand-in for unsealing. This "
               "measures unsealing directly on the instance.",
        "host": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "workers": workers,
        },
        "shard_size_note": "Shard size matters: the pool parallelises across "
                           "shards, so a commit with fewer shards than "
                           "workers cannot reach the full speedup.",
        "rows": rows,
    }

    # Separate the fixed cost from the marginal rate, when two sizes allow it.
    if len(rows) >= 2:
        a, b = rows[0], rows[-1]
        d_mib = b["plaintext_mib"] - a["plaintext_mib"]
        if d_mib > 0:
            marginal_pooled = d_mib / (b["pooled_s"] - a["pooled_s"])
            fixed_pooled = a["pooled_s"] - a["plaintext_mib"] / marginal_pooled
            marginal_serial = d_mib / (b["serial_s"] - a["serial_s"])
            gib = args.project_gib
            proj_serial = gib * 1024 / marginal_serial
            proj_pooled = fixed_pooled + gib * 1024 / marginal_pooled
            out["two_point_fit"] = {
                "marginal_pooled_mib_s": marginal_pooled,
                "fixed_pooled_s": fixed_pooled,
                "marginal_serial_mib_s": marginal_serial,
                "note": "Two points, so this is a fit and not a "
                        "characterisation. The fixed term is dominated by "
                        "worker-process startup, which a recovery pays once.",
            }
            out["projection"] = {
                "_warning": "ARITHMETIC, not measured. Assumes the marginal "
                            "rate holds to this size.",
                "state_gib": gib,
                "serial_s": proj_serial,
                "pooled_s": proj_pooled,
                "speedup": proj_serial / proj_pooled,
            }
            print(f"\nprojected at {gib} GiB: serial {proj_serial:.1f} s, "
                  f"pooled {proj_pooled:.1f} s "
                  f"({proj_serial / proj_pooled:.2f}x)  [ARITHMETIC]")

    with open(args.out, "w") as f:
        json.dump(out, f, indent=2)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
