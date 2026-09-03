"""Commit pipeline, phase two (Algorithm 1 in the paper).

Phase one (the GPU-to-CVM snapshot through the driver-encrypted staged
path) is torch/DCP territory and lives in storage.py; this module takes
the already-snapshotted rank-local shard bytes and runs the
cryptographic half: seal -> digest -> upload -> manifest -> anchored
append. The invariant it enforces is the paper's atomic commit point:

    a checkpoint exists, for the purposes of recovery, exactly when its
    manifest is anchored.

The client does not publish uploaded shards as a checkpoint until the receipt
verifies. On receipt failure this module reports failure. The append may already
have landed, so its service-side outcome is indeterminate even though the caller
must not credit it as durable. The caller must preserve the artifacts and
reconcile service history before retrying the same step or collecting them
(Algorithm 1's else-branch).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .anchor import Anchor, CommitRecord, Receipt
from .crypto import Sealer, check_shard_size
from .manifest import Manifest, ShardEntry, shard_digest
from .store import ObjectStore


@dataclass(frozen=True)
class CommitResult:
    committed: bool
    step: int
    manifest_digest_hex: str
    receipt: Receipt | None
    manifest_name: str | None


def _shard_object_name(job_id: str, incarnation: int, step: int,
                       index: int) -> str:
    return f"{job_id}/i{incarnation}/t{step}/shard{index}.sealed"


def _manifest_object_name(job_id: str, manifest_digest_hex: str) -> str:
    # Content-addressed: recovery fetches the manifest BY the digest the
    # commit record names, so a swapped manifest simply fails the fetch
    # comparison (Algorithm 2's H(M) != d refusal).
    return f"{job_id}/manifests/{manifest_digest_hex}.manifest"


def commit(sealer: Sealer, store: ObjectStore, anchor: Anchor,
           step: int, shards: list[bytes],
           layout: dict | None = None,
           seal_pool: "SealPool | None" = None) -> CommitResult:
    """Algorithm 1, phase two. `shards` are the snapshotted plaintext
    shard byte-strings for this rank set, in shard-index order.

    Pass `seal_pool` (sealpool.SealPool) to seal across worker processes.
    Threads would be the natural choice and do not work: the AEAD binding
    holds the GIL, so a thread pool measures 0.98x while processes reach
    5.07x -- see sealpool.py. Without a pool, sealing is serial, which is
    correct but an order of magnitude short of the paper's target for a
    full rank state.
    """
    # Refuse an oversized shard before anything is allocated, sealed, or
    # uploaded. Sealer.seal refuses on its own, and the pool's workers seal
    # through a Sealer too, but SealPool.seal_all first copies every shard
    # into a shared-memory block sized to the whole state: discovering the
    # problem inside a worker would mean asking the kernel for tens of
    # gigabytes in order to report something knowable from a length.
    for i, s in enumerate(shards):
        check_shard_size(step, i, len(s))

    if seal_pool is not None:
        ciphertexts = seal_pool.seal_all(step, shards)
    else:
        ciphertexts = [sealer.seal(step, i, s)
                       for i, s in enumerate(shards)]

    entries = []
    for index, c in enumerate(ciphertexts):
        h = shard_digest(c)                                    # digest line
        name = _shard_object_name(sealer.job_id, sealer.incarnation,
                                  step, index)
        store.put(name, c)                                     # upload line
        entries.append(ShardEntry(name=name, index=index, size=len(c),
                                  digest_hex=h.hex()))

    m = Manifest(job_id=sealer.job_id, epoch=sealer.epoch, step=step,
                 seal_incarnation=sealer.incarnation,
                 shards=tuple(entries), layout=layout or {})
    d_hex = m.digest().hex()
    manifest_name = _manifest_object_name(sealer.job_id, d_hex)
    store.put(manifest_name, m.canonical_bytes())

    receipt = anchor.append(CommitRecord(manifest_digest_hex=d_hex,
                                         step=step, epoch=sealer.epoch))
    if anchor.verify_receipt(receipt):                 # "rho verifies =>
        return CommitResult(True, step, d_hex, receipt, manifest_name)
    # Else-branch: do not publish as committed. The append may have landed, so
    # this is an indeterminate service-side outcome rather than proof of absence.
    return CommitResult(False, step, d_hex, None, None)


# ---------------------------------------------------------------------------
# Multi-rank commit (two-instance testbed; paper Section 4, "rank 0 assembles
# the manifest ... and that append is the atomic commit point").
#
# The single-rank commit() above builds a manifest from one rank's shards and
# appends once per call. Across two ranks that would give one anchor append
# per rank, i.e. 2N ledger records for N global commits, which destroys the
# atomic single-commit-point of Algorithm 1. The functions below let each rank
# seal ONLY its own shards, at DISJOINT rank-aware global shard indices so the
# (step, shard_index) nonce never repeats under the shared incarnation key,
# and let rank 0 aggregate every rank's fragment into ONE manifest carrying a
# Merkle root over the whole set, with EXACTLY ONE anchor append.
#
# There is no cryptographic collective here: each a3-highgpu-1g is a separate
# trust domain, so the authenticated shared frontier is the anchor plus the
# object store. A process-group barrier is a liveness device only, never the
# source of truth.
# ---------------------------------------------------------------------------


def seal_fragment(sealer: Sealer, store: ObjectStore, step: int,
                  shards: list[bytes], index_base: int = 0) -> list[ShardEntry]:
    """Legacy raw-fragment helper using a caller-supplied index range.

    Seal and upload one rank's shards at GLOBAL indices
    ``[index_base, index_base + len(shards))``.

    This compatibility helper cannot prove that separate callers chose disjoint
    ranges. Multi-rank callers must use ``seal_rank_fragment`` or
    ``commit_global``, which derive collision-free indices inside the pipeline.
    Sealing is serial here on purpose; per-rank sealing throughput is the
    single-rank RQ1 measurement (bench/cloud_commit.py), not this path.
    """
    if index_base < 0:
        raise ValueError("index_base must be non-negative")
    entries: list[ShardEntry] = []
    for local_i, s in enumerate(shards):
        gidx = index_base + local_i
        c = sealer.seal(step, gidx, s)
        name = _shard_object_name(sealer.job_id, sealer.incarnation, step, gidx)
        store.put(name, c)
        entries.append(ShardEntry(name=name, index=gidx, size=len(c),
                                  digest_hex=shard_digest(c).hex()))
    return entries


_MAX_SHARD_INDEX = (1 << 32) - 1


def rank_shard_index(rank: int, world_size: int, local_index: int) -> int:
    """Injectively encode ``(rank, local_index)`` in the existing 32-bit index.

    Interleaving ranks removes the old fixed-stride assumption: ranks may emit
    unequal, data-dependent shard counts without colliding, while existing
    manifests remain readable because the wire field is still ``shard_index``.
    """
    if world_size < 1:
        raise ValueError("world_size must be positive")
    if rank < 0 or rank >= world_size:
        raise ValueError("rank must be in [0, world_size)")
    if local_index < 0:
        raise ValueError("local_index must be non-negative")
    index = local_index * world_size + rank
    if index > _MAX_SHARD_INDEX:
        raise ValueError("rank-aware shard index exceeds the 32-bit nonce field")
    return index


def seal_rank_fragment(sealer: Sealer, store: ObjectStore, step: int,
                       shards: list[bytes], *, rank: int,
                       world_size: int) -> list[ShardEntry]:
    """Seal one rank using collision-free indices derived inside the pipeline."""
    entries: list[ShardEntry] = []
    for local_i, shard in enumerate(shards):
        global_i = rank_shard_index(rank, world_size, local_i)
        ciphertext = sealer.seal(step, global_i, shard)
        name = _shard_object_name(
            sealer.job_id, sealer.incarnation, step, global_i)
        store.put(name, ciphertext)
        entries.append(ShardEntry(
            name=name, index=global_i, size=len(ciphertext),
            digest_hex=shard_digest(ciphertext).hex()))
    return entries


def _fragment_object_name(job_id: str, step: int, rank: int) -> str:
    return f"{job_id}/fragments/t{step}/rank{rank}.json"


def publish_fragment(store: ObjectStore, job_id: str, step: int, rank: int,
                     entries: list[ShardEntry]) -> None:
    """Publish this rank's ShardEntry list so rank 0 can aggregate it. The
    payload is metadata only (names, indices, sizes, digests); the sealed
    bytes are already in the store."""
    payload = json.dumps(
        [{"name": e.name, "index": e.index, "size": e.size,
          "digest": e.digest_hex} for e in entries],
        sort_keys=True, separators=(",", ":")).encode("utf-8")
    store.put(_fragment_object_name(job_id, step, rank), payload)


def read_fragment(store: ObjectStore, job_id: str, step: int,
                  rank: int) -> list[ShardEntry]:
    """Read one rank's published fragment. Raises KeyError if absent."""
    raw = store.get(_fragment_object_name(job_id, step, rank))
    return [ShardEntry(name=o["name"], index=o["index"], size=o["size"],
                       digest_hex=o["digest"])
            for o in json.loads(raw.decode("utf-8"))]


def read_all_fragments(store: ObjectStore, job_id: str, step: int,
                       world_size: int) -> list[ShardEntry]:
    """Concatenate every rank's fragment for this step, in rank order."""
    out: list[ShardEntry] = []
    for r in range(world_size):
        out.extend(read_fragment(store, job_id, step, r))
    return out


def aggregate_and_commit(store: ObjectStore, anchor: Anchor, *, job_id: str,
                         epoch: int, step: int, seal_incarnation: int,
                         entries: list[ShardEntry],
                         layout: dict | None = None) -> CommitResult:
    """Rank 0 only: build ONE manifest over every rank's shard entries and
    perform EXACTLY ONE anchor append (the atomic commit point).

    Refuses a duplicate global shard index outright: two shards at the same
    ``(step, index)`` would have been sealed under the same ``(key, nonce)``
    pair, the misuse the incarnation key schedule exists to prevent. The
    Merkle root the manifest carries is over the ciphertext digests of the
    whole cross-rank set, so removing or foreign-substituting any rank's
    shards changes the anchored digest and is refused at recovery.
    """
    indices = [e.index for e in entries]
    if len(set(indices)) != len(indices):
        raise ValueError(
            "duplicate global shard index in the aggregated set: a "
            "(step, shard_index) nonce would repeat under the shared "
            "incarnation key. Use the rank-aware shard-index mapping.")
    ordered = tuple(sorted(entries, key=lambda e: e.index))
    m = Manifest(job_id=job_id, epoch=epoch, step=step,
                 seal_incarnation=seal_incarnation, shards=ordered,
                 layout=layout or {})
    d_hex = m.digest().hex()
    manifest_name = _manifest_object_name(job_id, d_hex)
    store.put(manifest_name, m.canonical_bytes())
    receipt = anchor.append(CommitRecord(manifest_digest_hex=d_hex,
                                         step=step, epoch=epoch))
    if anchor.verify_receipt(receipt):
        return CommitResult(True, step, d_hex, receipt, manifest_name)
    return CommitResult(False, step, d_hex, None, None)


def commit_global(sealer: Sealer, store: ObjectStore, anchor: Anchor, *,
                  step: int, shards: list[bytes], rank: int, world_size: int,
                  index_base: int | None = None, layout: dict | None = None,
                  barrier=lambda: None) -> CommitResult | None:
    """One global commit across ``world_size`` ranks.

    Every rank seals its own ``shards`` at indices derived injectively from
    ``(rank, world_size, local_index)`` and publishes its fragment; a liveness
    ``barrier`` then lets rank 0
    aggregate all fragments into ONE manifest and append ONCE. Returns the
    CommitResult on rank 0 and None on every other rank, for only rank 0
    holds the commit point. ``barrier`` is ``dist.barrier`` in the two-VM
    driver and a no-op when a single-process caller has already published
    every rank's fragment.
    """
    # ``index_base`` remains an accepted keyword for source compatibility with
    # older callers, but is deliberately ignored.  Computing indices here is
    # what removes the unsafe caller-selected fixed stride.
    entries = seal_rank_fragment(sealer, store, step, shards, rank=rank,
                                 world_size=world_size)
    publish_fragment(store, sealer.job_id, step, rank, entries)
    barrier()
    result: CommitResult | None = None
    if rank == 0:
        all_entries = read_all_fragments(store, sealer.job_id, step,
                                         world_size)
        result = aggregate_and_commit(
            store, anchor, job_id=sealer.job_id, epoch=sealer.epoch, step=step,
            seal_incarnation=sealer.incarnation, entries=all_entries,
            layout=layout)
    barrier()
    return result
