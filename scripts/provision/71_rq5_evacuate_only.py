#!/usr/bin/env python3
"""Run ONLY the RQ5 evacuation window, for the guest shutdown path.

Why this exists rather than `cloud_commit --rq5`.

`cloud_commit.run()` executes six benchmark stages before it reaches the RQ5
block: phase one, sealing scaling, upload, anchor, end to end, and the async
overlap. Measured on the instance, the whole invocation is about two minutes
and the evacuation window is the LAST thing it does. Compute Engine's ACPI
grace on a stop is roughly ninety seconds, so driven from the shutdown path
that invocation is killed before the window it exists to measure has begun.
The first attempt did exactly that, and the record showed exit 124 with an
empty stdout.

This driver calls the same `rq5_window` function with the same arguments, and
skips the five stages that are irrelevant to an evacuation. It deliberately
does NOT modify the benchmark: the measurement code is untouched, so the number
this produces is comparable to the RQ5 rows already in the paper.

Two properties matter on a path that may be killed at any moment:

  * The JSON is written BEFORE anything is printed, for exactly the reason
    cloud_commit had to be fixed for. A report that cannot render must never
    cost a measurement that has already been taken.
  * Each window is appended to the output file as soon as it completes, so a
    kill during window two does not discard window one.

Usage:
    71_rq5_evacuate_only.py --out OUT.json [--windows 30] [--state-gib 21]
        [--shard-mib 64] [--seal processes] [--upload-streams 16]
        [--gcs-bucket B --gcs-project P --gcs-prefix PFX]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.expanduser("~"))

from sealpoint.bench.cloud_commit import (        # noqa: E402
    MIB, _build_anchor, _build_store, _default_workers, _gcp_metadata,
    _gpu_provenance, _parse_float_list, rq5_window,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--windows", default="30")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--state-gib", type=float, default=21.0)
    ap.add_argument("--shard-mib", type=float, default=64.0)
    ap.add_argument("--seal", default="processes",
                    choices=["threads", "processes"])
    ap.add_argument("--upload-streams", type=int, default=16)
    ap.add_argument("--gcs-bucket", default=None)
    ap.add_argument("--gcs-project", default=None)
    ap.add_argument("--gcs-prefix", default="rq5shutdown/")
    ap.add_argument("--local-store-dir", default="/tmp/sealpoint_rq5_store")
    ap.add_argument("--retry-deadline", type=float, default=30.0)
    ap.add_argument("--anchor", default="local")
    ap.add_argument("--anchor-path", default="/tmp/sealpoint_rq5_ledger")
    ap.add_argument("--metadata-timeout", type=float, default=1.0)
    a = ap.parse_args()

    caveats: list[str] = []
    job_key = bytes(range(32))
    store, store_label, _desc = _build_store(a, caveats)
    anchor = _build_anchor(a, caveats)
    commit_epoch = max(0, anchor.latest_epoch_hint())
    gpu = _gpu_provenance()
    use_cuda = bool(gpu["cuda_available"])
    if not use_cuda:
        caveats.append(
            "Evacuation ran WITHOUT the phase-one GPU snapshot (no CUDA), so "
            "the fraction omits the GPU to CVM transfer and is an OPTIMISTIC "
            "bound on this machine.")

    target = int(a.state_gib * 1024 ** 3)
    shard_bytes = int(a.shard_mib * MIB)
    workers = max(_default_workers())

    doc = {
        "_what": ("RQ5 evacuation window only, driven from the guest shutdown "
                  "path. Same rq5_window function as cloud_commit --rq5, with "
                  "the five preceding benchmark stages skipped so the window "
                  "fits inside the platform's grace period."),
        "invoked_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "config": {"windows_s": _parse_float_list(a.windows), "reps": a.reps,
                   "state_gib": a.state_gib, "shard_mib": a.shard_mib,
                   "seal_mode": a.seal, "upload_streams": a.upload_streams,
                   "store": store_label, "anchor": type(anchor).__name__,
                   "commit_epoch": commit_epoch, "workers": workers,
                   "cuda": use_cuda},
        "gcp": _gcp_metadata(a.metadata_timeout),
        "gpu": gpu,
        "windows": [],
        "caveats": caveats,
    }

    def flush():
        """Persist after every window, because this may be killed mid-run."""
        tmp = a.out + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(doc, fh, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, a.out)

    flush()
    for w_s in _parse_float_list(a.windows):
        for rep in range(a.reps):
            r = rq5_window(w_s, target, shard_bytes, workers, job_key, store,
                           store_label, anchor,
                           incarnation=100 + len(doc["windows"]),
                           use_cuda=use_cuda, seal_mode=a.seal,
                           upload_streams=a.upload_streams,
                           epoch=commit_epoch)
            r["rep"] = rep
            doc["windows"].append(r)
            flush()

    try:
        print(f"{'window s':>9}{'waves':>7}{'evacuated MiB':>15}"
              f"{'fraction':>10}{'MiB/s':>10}{'anchored':>10}")
        for r in doc["windows"]:
            print(f"{r['window_s']:>9.0f}{r['waves_completed']:>7}"
                  f"{r['evacuated_bytes'] / MIB:>15.1f}"
                  f"{r['evacuated_fraction'] * 100:>9.2f}%"
                  f"{r['achieved_mib_s']:>10.1f}"
                  f"{str(r['anchored_within_window']):>10}")
    except Exception as exc:                                   # noqa: BLE001
        traceback.print_exc()
        print(f"\nThe REPORT failed to render ({exc!r}). The RUN DID NOT "
              f"FAIL: {a.out} is written and complete.")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
