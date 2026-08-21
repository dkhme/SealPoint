#!/usr/bin/env python3
"""The object-store attacks of RQ4, against a LIVE anchor and a LIVE store.

`sealpoint/adversarial/harness.py` records `anchor_realization` as
"LocalFileAnchor (TEST DOUBLE)". Its attacks are built around a ledger it can
edit, which is exactly what a real CCF service forbids, so several of them
cannot be run live by construction. This script runs the ones that can.

Six of the ten attacks manipulate only the object store and leave the ledger
untouched, so they are meaningful against a real anchor: rolling the bucket
back, replaying an older manifest, deleting a shard, flipping a bit, and mixing
shards across commits. The remaining four require reverting, forking, or
cloning ledger state and stay scoped to the harness.

The upgrade this buys is not a new mechanism. It is that the anchored digest
each refusal is checked against now comes from a receipt-verified append to a
real service rather than from a file this process wrote.

METHOD NOTE, and it dictates the structure. `recovery.recover` selects the
newest commit record in the proven prefix via `anchor.latest_commit`, which does
NOT filter by job (see anchor.py). Against a shared ledger, recovering job A
after job B has committed selects B's record. Every attack below therefore runs
as one strictly sequential episode: commit this attack's own history, mutate the
store, recover immediately, before anything else appends. Do not parallelise
this script, and do not run it while a benchmark is committing.

Usage:
    adversarial_live.py OUT.json --anchor ~/anchor.json --gcs-bucket B [--gcs-project P]
    adversarial_live.py OUT.json --local          # pre-flight, no cloud
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.expanduser("~"))
sys.path.insert(0, os.getcwd())

from sealpoint.anchor import LocalFileAnchor                    # noqa: E402
from sealpoint.crypto import Sealer                             # noqa: E402
from sealpoint.keyrelease import bench_job_key                  # noqa: E402
from sealpoint.pipeline import commit as pipeline_commit        # noqa: E402
from sealpoint.recovery import RollbackRefused, recover         # noqa: E402
from sealpoint.store import LocalDirStore                        # noqa: E402


class _DeletableLocalDirStore(LocalDirStore):
    """LocalDirStore has no delete; the pre-flight needs one.

    Script-local rather than a change to sealpoint/store.py: GCSStore already
    provides delete, so only the pre-flight double is missing it, and the live
    path this script exists to exercise does not use this class at all.
    """

    def delete(self, name: str) -> bool:
        try:
            os.remove(self._path(name))
            return True
        except FileNotFoundError:
            return False

SHARDS_PER_COMMIT = 4
SHARD_BYTES = 256 * 1024
STEPS = (100, 200, 300)


def _shards(step: int) -> list[bytes]:
    """Deterministic per-step payloads, distinct across steps so a shard
    swapped in from another commit really is foreign bytes."""
    return [hashlib.sha256(f"{step}:{i}".encode()).digest()
            * (SHARD_BYTES // 32) for i in range(SHARDS_PER_COMMIT)]


def _layout() -> dict:
    return {"dcp_files": [f"shard{i}" for i in range(SHARDS_PER_COMMIT)],
            "world_size_at_save": SHARDS_PER_COMMIT}


class Episode:
    """One attack's own job: its history, its mutation, its recovery."""

    def __init__(self, anchor, store, job: str, epoch: int):
        self.anchor, self.store, self.job, self.epoch = anchor, store, job, epoch
        self.key = bench_job_key(job)
        self.sealer = Sealer(self.key, job, epoch, 0)
        self.digests: list[str] = []

    def build(self) -> None:
        for step in STEPS:
            res = pipeline_commit(self.sealer, self.store, self.anchor,
                                  step=step, shards=_shards(step),
                                  layout=_layout())
            self.digests.append(res.manifest_digest_hex)

    def keys_for(self, which: int) -> list[str]:
        """Object keys of the commit at index `which`, newest is -1."""
        step = STEPS[which]
        return [f"{self.job}/i0/t{step}/shard{i}.sealed"
                for i in range(SHARDS_PER_COMMIT)]

    def manifest_key(self, which: int) -> str:
        return f"{self.job}/manifests/{self.digests[which]}.manifest"

    def recover(self) -> tuple[bool, str]:
        try:
            recover(self.key, self.job, ("w0",), ("att0",),
                    self.anchor, self.store)
            return False, ""
        except RollbackRefused as exc:
            return True, str(exc)


def _episode(anchor, store, tag: str, epoch: int, mutate) -> dict:
    """Run one attack. `mutate(ep)` edits the store and returns a note."""
    job = f"advlive-{tag}-{int(epoch)}"
    ep = Episode(anchor, store, job, epoch)
    ep.build()
    note = mutate(ep)
    t0 = time.perf_counter()
    refused, reason = ep.recover()
    dt = (time.perf_counter() - t0) * 1000
    return {"attack": tag, "job_id": job, "mutation": note,
            "sealpoint_refused": refused, "refusal_reason": reason,
            "time_to_outcome_ms": round(dt, 3)}


# -- the mutations ---------------------------------------------------------

def _m_rollback_previous(ep: Episode) -> str:
    ep.store.delete(ep.manifest_key(-1))
    return "deleted the newest commit's manifest, as a bucket restored to the previous commit"


def _m_rollback_to_first(ep: Episode) -> str:
    for w in (-1, -2):
        ep.store.delete(ep.manifest_key(w))
    return "deleted every manifest but the first, discarding two commits"


def _m_replayed_manifest(ep: Episode) -> str:
    old = ep.store.get(ep.manifest_key(0))
    ep.store.put(ep.manifest_key(-1), old)
    return "served commit 1's manifest bytes at the newest commit's manifest key"


def _m_deleted_shard(ep: Episode) -> str:
    ep.store.delete(ep.keys_for(-1)[1])
    return "deleted shard 1 of the newest commit"


def _m_bit_flip(ep: Episode) -> str:
    k = ep.keys_for(-1)[2]
    raw = bytearray(ep.store.get(k))
    raw[len(raw) // 2] ^= 0x01
    ep.store.put(k, bytes(raw))
    return "flipped one bit in the middle of shard 2 of the newest commit"


def _m_cross_commit_mixing(ep: Episode) -> str:
    foreign = ep.store.get(ep.keys_for(0)[0])
    ep.store.put(ep.keys_for(-1)[0], foreign)
    return "replaced shard 0 of the newest commit with shard 0 of the first"


ATTACKS = [
    ("rollback_to_previous_commit", _m_rollback_previous),
    ("rollback_to_much_older_commit", _m_rollback_to_first),
    ("replayed_manifest", _m_replayed_manifest),
    ("deleted_shard", _m_deleted_shard),
    ("single_bit_flip", _m_bit_flip),
    ("cross_commit_shard_mixing", _m_cross_commit_mixing),
]


def _honest(anchor, store, epoch: int, trials: int) -> dict:
    """The other half of the claim: a system that refused everything would
    score perfectly and be useless."""
    out = []
    for t in range(trials):
        job = f"advlive-honest-{int(epoch)}-{t}"
        ep = Episode(anchor, store, job, epoch)
        ep.build()
        t0 = time.perf_counter()
        refused, reason = ep.recover()
        out.append({"trial": t, "refused": refused, "reason": reason,
                    "ms": round((time.perf_counter() - t0) * 1000, 3)})
        epoch += 1
    return {"trials": len(out), "false_refusals": sum(1 for r in out if r["refused"]),
            "mean_ms": round(sum(r["ms"] for r in out) / max(1, len(out)), 3),
            "detail": out, "next_epoch": epoch}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--anchor")
    ap.add_argument("--gcs-bucket")
    ap.add_argument("--gcs-project")
    ap.add_argument("--gcs-prefix", default="advlive/")
    ap.add_argument("--local", action="store_true",
                    help="pre-flight against a local anchor and directory store")
    ap.add_argument("--honest-trials", type=int, default=5)
    args = ap.parse_args()

    if os.path.exists(args.out):
        print(f"REFUSING to overwrite {args.out}")
        return 2

    tmp = None
    if args.local:
        tmp = tempfile.mkdtemp(prefix="advlive-")
        anchor = LocalFileAnchor(os.path.join(tmp, "ledger"),
                                 b"preflight-identity-key-000000000")
        store = _DeletableLocalDirStore(os.path.join(tmp, "store"))
        realization = "LOCAL PRE-FLIGHT: LocalFileAnchor + LocalDirStore"
    else:
        from types import SimpleNamespace
        from sealpoint.bench.cloud_commit import _build_anchor, _build_store
        caveats: list[str] = []
        ns = SimpleNamespace(anchor=args.anchor, gcs_bucket=args.gcs_bucket,
                             gcs_project=args.gcs_project,
                             gcs_prefix=args.gcs_prefix,
                             local_store_dir=None, retry_deadline=30.0)
        anchor = _build_anchor(ns, caveats)
        store, _label, store_repr = _build_store(ns, caveats)
        realization = f"LIVE: {type(anchor).__name__} + {store_repr}"

    # Every commit must carry an epoch the ledger will accept, and the ledger
    # is shared, so the floor is whatever it already holds.
    hint = getattr(anchor, "latest_epoch_hint", None)
    epoch = max(0, hint()) if callable(hint) else 0

    results = []
    for tag, mutate in ATTACKS:
        epoch += 1
        r = _episode(anchor, store, tag, epoch, mutate)
        results.append(r)
        print(f"  {tag:34s} refused={r['sealpoint_refused']}  "
              f"{r['refusal_reason'][:64]}", flush=True)

    epoch += 1
    honest = _honest(anchor, store, epoch, args.honest_trials)
    print(f"  honest: {honest['trials']} trials, "
          f"{honest['false_refusals']} false refusals", flush=True)

    out = {
        "anchor_realization": realization,
        "scope": ("the six RQ4 attacks that manipulate ONLY the object store. "
                  "The four that revert, fork, or clone ledger state cannot be "
                  "run against a real CCF service and stay scoped to "
                  "sealpoint/adversarial/harness.py."),
        "method_note": ("recovery.recover selects the newest commit record in "
                        "the proven prefix without filtering by job, so each "
                        "attack runs as a sequential episode with its own job "
                        "and recovers before anything else appends."),
        "results": results,
        "honest_control": {k: v for k, v in honest.items() if k != "next_epoch"},
        "summary": {
            "attacks": len(results),
            "refused": sum(1 for r in results if r["sealpoint_refused"]),
            "all_refused": all(r["sealpoint_refused"] for r in results),
            "false_refusals": honest["false_refusals"],
        },
    }
    with open(args.out, "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
    print(f"\nwrote {args.out}")
    ok = out["summary"]["all_refused"] and honest["false_refusals"] == 0
    print("ALL REFUSED, NO FALSE REFUSAL" if ok else "CHECK THE RESULTS")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
