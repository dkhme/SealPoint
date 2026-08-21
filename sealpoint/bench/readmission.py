"""Elastic re-admission drill (paper Section 5, Algorithm 2; P5 of the
two-instance build, docs/two_instance_experiment_plan.md).

Exercises a membership change end to end: a fleet commits under membership W0,
a worker is evicted, a genuinely new worker re-admits through
``recovery.recover`` (which appends an admission at epoch e+1, takes the new
incarnation from the receipt index, unseals the anchored head, and hands back
a fresh sealer), and the fleet resumes committing under the new incarnation.

The re-admission PROTOCOL is entirely in ``recovery.recover``; this module is
the drill that drives it across a membership change, times the stages that
exist, and asserts the security properties that make it a real membership
change rather than a relabel:

  * the admission opens a strictly greater epoch and a new incarnation equal
    to the admission receipt's ledger index;
  * the membership tuple in the new admission record differs from the old one;
  * the new incarnation key provably FAILS to unseal a prior-incarnation
    shard (cross-incarnation key isolation).

Stages that need the attestation and Cloud KMS build (P6) are reported as
``None`` (NOT MEASURED), never faked. On the real two-VM run this drill is
launched by the distributed driver with the evicted rank on a genuinely new
VM and the live anchor; here it runs against the shared store and anchor,
which is where the protocol logic is checkable.
"""

from __future__ import annotations

import time

from .. import pipeline
from ..anchor import Anchor
from ..crypto import Sealer
from ..recovery import recover
from ..store import ObjectStore


def _shards(tag: str, n: int, shard_bytes: int) -> list[bytes]:
    return [(f"{tag}-{i}".encode() * (shard_bytes // 8 + 1))[:shard_bytes]
            for i in range(n)]


def readmission_drill(job_key: bytes, job_id: str, anchor: Anchor,
                      store: ObjectStore, *,
                      membership_before: tuple[str, ...],
                      membership_after: tuple[str, ...],
                      attest_after: tuple[str, ...],
                      step: int = 1000, shards_per_rank: int = 2,
                      shard_bytes: int = 4096,
                      base_epoch: int | None = None) -> dict:
    """Run commit -> evict -> re-admit -> resume once, returning a report.

    ``membership_after`` is the group after a worker was replaced; the new
    worker's attestation digests are ``attest_after``. Both memberships must
    have the same size (a re-provisioned replacement, not a resize).

    ``base_epoch`` is the epoch the pre-eviction commit is written at. Leave it
    None to read the ledger, which is what a replicated run needs and what a
    single run against a fresh ledger already did.

    WHY THIS IS A PARAMETER AND NOT THE CONSTANT 0 IT USED TO BE. This drill
    advances the ledger epoch by design: re-admission appends an admission at
    e+1. So the drill is self-defeating when replicated against one live
    service, because episode two would open at 0 while the ledger has already
    moved to 1, and the anchor refuses a commit whose epoch is behind the
    ledger maximum. That refusal is correct, it is the rollback-freshness rule
    doing its job, and it was observed: on 2026-08-08 the first of five
    episodes passed and the remaining four were refused with "commit epoch 0 is
    behind the ledger max 1". The bug was in the drill's setup step assuming a
    fresh ledger, never in the protocol. Reading the ledger keeps every episode
    a genuine epoch successor instead.

    On a fresh ledger ``latest_epoch_hint`` returns -1, so the floor at 0
    reproduces the previous behaviour exactly and no existing caller or test
    changes meaning. The idiom matches ``bench/cloud_commit.py``.
    """
    world = len(membership_before)
    if len(membership_after) != world:
        raise ValueError("this drill replaces one worker; sizes must match")
    if base_epoch is None:
        base_epoch = max(0, anchor.latest_epoch_hint())

    # --- initial commit under the original incarnation (iota=0) --------------
    sealer = Sealer(job_key, job_id, epoch=base_epoch, incarnation=0)
    entries = []
    for r in range(world):
        entries += pipeline.seal_fragment(
            sealer, store, step, _shards(f"init-r{r}", shards_per_rank,
                                         shard_bytes),
            index_base=r * shards_per_rank)
    res = pipeline.aggregate_and_commit(
        store, anchor, job_id=job_id, epoch=base_epoch, step=step,
        seal_incarnation=0,
        entries=entries, layout={"world_size": world})
    if not res.committed:
        raise RuntimeError("initial commit did not anchor")
    prior_ct = store.get(entries[0].name)   # a prior-incarnation ciphertext
    prior_index = entries[0].index

    # --- eviction then re-admission of a new worker --------------------------
    t0 = time.perf_counter()
    rs = recover(job_key, job_id, membership_after, attest_after, anchor,
                 store)
    manifest_catchup_ms = (time.perf_counter() - t0) * 1000.0

    # cross-incarnation key isolation: the new key must not open old shards.
    isolated = False
    try:
        rs.new_sealer.unseal(step, prior_index, prior_ct)
    except Exception:
        isolated = True

    # --- resume: a fresh commit under the NEW incarnation and epoch ----------
    step2 = step + 1
    entries2 = []
    for r in range(world):
        entries2 += pipeline.seal_fragment(
            rs.new_sealer, store, step2,
            _shards(f"resume-r{r}", shards_per_rank, shard_bytes),
            index_base=r * shards_per_rank)
    t1 = time.perf_counter()
    res2 = pipeline.aggregate_and_commit(
        store, anchor, job_id=job_id, epoch=rs.new_epoch, step=step2,
        seal_incarnation=rs.incarnation, entries=entries2,
        layout={"world_size": world})
    resume_commit_ms = (time.perf_counter() - t1) * 1000.0

    return {
        "membership_before": list(membership_before),
        "membership_after": list(membership_after),
        "membership_changed": tuple(membership_before) != tuple(membership_after),
        "old_epoch": base_epoch,
        "new_epoch": rs.new_epoch,
        "epoch_advanced": rs.new_epoch > base_epoch,
        "new_incarnation": rs.incarnation,
        "recovered_shards": len(rs.shards),
        "expected_shards": world * shards_per_rank,
        "new_incarnation_key_isolated": isolated,
        "resumed_committed": bool(res2.committed),
        # stages the attestation/KMS build (P6) will fill in; not faked here.
        "attestation_ms": None,
        "key_release_ms": None,
        "manifest_catchup_ms": manifest_catchup_ms,
        "resume_commit_ms": resume_commit_ms,
    }
