#!/usr/bin/env python3
"""Object-store READ rate, the last unmeasured term in RQ2's denominator.

`upload_rate.py` says of itself, in its own header, "Writes only, no reads, no
egress". That was the right scope for RQ1, where the commit path only ever
writes. It is the wrong scope for RQ2, because **recovery reads**, and the
evaluation has been quoting a write rate with an explicit disclaimer that it is
the wrong direction. This measures the right direction.

Why the distinction is not pedantic. Cloud Storage reads and writes do not go
through the same path: a write is durably committed across replicas before it is
acknowledged, a read can be served from whichever replica is closest and can be
range-requested. There is no reason to expect the two rates to match, and the
paper should not assume they do in either direction.

Method. Objects are written once, then read back, so the read is of real objects
in the real bucket from the real instance. Reads are timed serially and across a
thread pool, at two object sizes, because RQ1 already established that
concurrency rather than object size is what moves this store. A cold-versus-warm
distinction is not attempted: there is no way from a tenant's position to
guarantee a cold read, so every number here should be read as "at least this
fast", which is the conservative direction for a recovery-time bound.

Objects written by this script are deleted at the end. Objects it was pointed at
with --existing-prefix are never deleted.

Usage:
    download_rate.py OUT.json [--existing-prefix PREFIX]

Refuses to overwrite OUT.json, as the rest of this project does.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.expanduser("~"))

from sealpoint.gcs_store import GCSStore  # noqa: E402

BUCKET = "sealpoint-rq1-PROJECT_ID-uc1"
PROJECT = "PROJECT_ID"
PREFIX = "downloadrate/"
MIB = 1024 ** 2


def _payload(nbytes: int) -> bytes:
    block = os.urandom(64 * MIB)
    if nbytes <= len(block):
        return block[:nbytes]
    reps = nbytes // len(block)
    rest = nbytes - reps * len(block)
    return block * reps + block[:rest]


def _read_serial(store: GCSStore, keys: list[str], size: int) -> dict:
    per = []
    t0 = time.perf_counter()
    for k in keys:
        s = time.perf_counter()
        blob = store.get(k)
        per.append(time.perf_counter() - s)
        if len(blob) != size:
            raise RuntimeError(f"{k}: read {len(blob)} bytes, expected {size}")
    dt = time.perf_counter() - t0
    total = len(keys) * size
    return {
        "mode": "serial", "objects": len(keys), "object_bytes": size,
        "total_bytes": total, "seconds": dt, "mib_per_s": total / MIB / dt,
        "per_object_s": per,
        "per_object_mib_per_s": [size / MIB / x for x in per],
        "slowest_over_fastest": max(per) / min(per) if per else None,
    }


def _read_parallel(store: GCSStore, keys: list[str], size: int,
                   workers: int) -> dict:
    def one(k: str) -> int:
        return len(store.get(k))

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        lens = list(pool.map(one, keys))
    dt = time.perf_counter() - t0
    if any(n != size for n in lens):
        raise RuntimeError("short read in the parallel arm")
    total = len(keys) * size
    return {
        "mode": "parallel", "workers": workers, "objects": len(keys),
        "object_bytes": size, "total_bytes": total, "seconds": dt,
        "mib_per_s": total / MIB / dt,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    out_path = sys.argv[1]
    if os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 1

    store = GCSStore(bucket=BUCKET, project=PROJECT, prefix=PREFIX)
    results = []
    written: list[str] = []

    # Two object sizes, matching the shapes the pipeline actually produces: the
    # 1 GiB chunk the sealed path writes, and the 64 MiB shard the evacuation
    # path writes.
    for size_mib, count in ((1024, 4), (64, 16)):
        size = size_mib * MIB
        tag = f"s{size_mib}"
        blob = _payload(size)
        keys = [f"{tag}/o{i}" for i in range(count)]
        for k in keys:
            store.put(k, blob)
        written.extend(keys)
        del blob

        results.append(_read_serial(store, keys, size))
        for w in (8, 16):
            results.append(_read_parallel(store, keys, size, w))

    for k in written:
        try:
            store.delete(k)
        except Exception as exc:  # noqa: BLE001
            print(f"warning: could not delete {k}: {exc}")

    best_serial = max(r["mib_per_s"] for r in results if r["mode"] == "serial")
    best_par = max(r["mib_per_s"] for r in results if r["mode"] == "parallel")

    doc = {
        "_what": ("Cloud Storage READ rate from the confidential a3-highgpu-1g, "
                  "measured because recovery reads and every rate the paper had "
                  "was a write rate."),
        "_caveat": ("No cold-versus-warm distinction is attempted, because a "
                    "tenant cannot force a cold read. Treat every figure as a "
                    "lower bound on read throughput, which is the conservative "
                    "direction for a recovery-time bound."),
        "bucket": BUCKET,
        "runs": results,
        "summary": {
            "best_serial_mib_per_s": best_serial,
            "best_parallel_mib_per_s": best_par,
            "concurrency_speedup": best_par / best_serial if best_serial else None,
        },
        "provenance": {
            "hostname": os.uname().nodename,
            "cpu_count": os.cpu_count(),
            "measured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    }

    with open(out_path, "w") as fh:
        json.dump(doc, fh, indent=1)

    print(f"{'mode':<10}{'workers':>8}{'obj MiB':>9}{'n':>4}{'s':>9}{'MiB/s':>9}")
    for r in results:
        print(f"{r['mode']:<10}{r.get('workers', ''):>8}"
              f"{r['object_bytes'] // MIB:>9}{r['objects']:>4}"
              f"{r['seconds']:>9.2f}{r['mib_per_s']:>9.1f}")
    print(f"\nbest serial {best_serial:.1f} MiB/s, best parallel "
          f"{best_par:.1f} MiB/s, concurrency worth "
          f"{best_par / best_serial:.2f}x")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
