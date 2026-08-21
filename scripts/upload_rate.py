#!/usr/bin/env python3
"""Settle whether the commit-path upload rate is an object-size effect.

Phase two of a 1.5b commit uploaded 18.07 GiB in about 151 s, or 133 MiB/s,
against 402 to 940 MiB/s recorded elsewhere in this project. Three
possibilities: the recorded figure came from a different object size, a single
stream from a confidential VM is simply slower, or the serial loop is the
limit. This separates them by writing the same total bytes three ways through
the same GCSStore.put the commit path uses.

A: 4 objects of 1 GiB, serial          <- the commit path's shape today
B: 64 objects of 64 MiB, serial        <- the shape the recorded figure used
C: 8 objects of 1 GiB, 8 concurrent    <- the shape the proposed fix would use

C is the one that decides whether parallel upload is worth implementing: if a
single stream is the ceiling, concurrency buys nothing and the finding is a
platform fact rather than a fixable defect.

Objects are deleted afterwards. Writes only, no reads, no egress.
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.expanduser("~"))

from sealpoint.gcs_store import GCSStore  # noqa: E402

BUCKET = "sealpoint-rq1-PROJECT_ID-uc1"
PROJECT = "PROJECT_ID"
PREFIX = "uploadrate/"
MIB = 1024 ** 2
GIB = 1024 ** 3


def _payload(nbytes: int) -> bytes:
    """Incompressible-enough bytes without paying urandom for every GiB."""
    block = os.urandom(64 * MIB)
    if nbytes <= len(block):
        return block[:nbytes]
    reps = nbytes // len(block)
    rest = nbytes - reps * len(block)
    return block * reps + block[:rest]


def _run_serial(store: GCSStore, tag: str, count: int, size: int) -> dict:
    blob = _payload(size)
    keys = [f"{tag}/o{i}" for i in range(count)]
    t0 = time.perf_counter()
    for k in keys:
        store.put(k, blob)
    dt = time.perf_counter() - t0
    total = count * size
    return {
        "mode": "serial", "objects": count, "object_bytes": size,
        "total_bytes": total, "seconds": dt,
        "mib_per_s": total / MIB / dt, "keys": keys,
    }


def _run_parallel(store: GCSStore, tag: str, count: int, size: int,
                  workers: int) -> dict:
    blob = _payload(size)
    keys = [f"{tag}/o{i}" for i in range(count)]
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda k: store.put(k, blob), keys))
    dt = time.perf_counter() - t0
    total = count * size
    return {
        "mode": "parallel", "workers": workers, "objects": count,
        "object_bytes": size, "total_bytes": total, "seconds": dt,
        "mib_per_s": total / MIB / dt, "keys": keys,
    }


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "upload_rate.json"
    if os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 2

    store = GCSStore(BUCKET, project=PROJECT, prefix=PREFIX)
    results = {}

    print("A: 4 x 1 GiB serial", flush=True)
    results["A_1gib_serial"] = _run_serial(store, "a", 4, GIB)
    print("   {:.1f} MiB/s in {:.1f} s".format(
        results["A_1gib_serial"]["mib_per_s"],
        results["A_1gib_serial"]["seconds"]), flush=True)

    print("B: 64 x 64 MiB serial", flush=True)
    results["B_64mib_serial"] = _run_serial(store, "b", 64, 64 * MIB)
    print("   {:.1f} MiB/s in {:.1f} s".format(
        results["B_64mib_serial"]["mib_per_s"],
        results["B_64mib_serial"]["seconds"]), flush=True)

    print("C: 8 x 1 GiB, 8 concurrent", flush=True)
    results["C_1gib_parallel8"] = _run_parallel(store, "c", 8, GIB, 8)
    print("   {:.1f} MiB/s in {:.1f} s".format(
        results["C_1gib_parallel8"]["mib_per_s"],
        results["C_1gib_parallel8"]["seconds"]), flush=True)

    # Clean up: this is benchmark debris, not a checkpoint.
    deleted = 0
    for r in results.values():
        for k in r.pop("keys"):
            try:
                store.delete(k)
                deleted += 1
            except Exception as exc:                     # noqa: BLE001
                print(f"   delete {k} failed: {exc}")
    results["objects_deleted"] = deleted

    results["_interpretation"] = (
        "A versus B isolates object size at fixed concurrency. A versus C "
        "isolates concurrency at fixed object size. If C is close to A, one "
        "stream is not the limit and the serial loop in pipeline.commit is; "
        "if C is close to A's rate times one, the platform is the limit and "
        "parallel upload would buy nothing."
    )
    results["_context"] = {
        "commit_path_measured_mib_per_s": 133.0,
        "commit_path_note": "18.07 GiB in about 151 s of upload span, rq1g "
                            "t400, from GCS object timestamps",
        "recorded_elsewhere_mib_per_s": [402.0, 940.0],
    }

    with open(out_path, "w") as fh:
        json.dump(results, fh, indent=1, sort_keys=True)
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
