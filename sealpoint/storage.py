"""PyTorch Distributed Checkpoint integration (paper Section 7).

Design rationale, and why this is a WRAPPER rather than a custom
StorageWriter subclass
----------------------------------------------------------------------
DCP's own `FileSystemWriter` already produces exactly the artifact
SealPoint wants to seal: one file per rank plus a `.metadata` file
carrying the layout DCP needs for load-time re-sharding onto a changed
world size. Re-implementing `StorageWriter` to encrypt each write plan
item in-flight would put SealPoint's cryptography inside DCP's chunking
and threading logic, which is (a) the part of DCP most likely to change
across releases, and (b) precisely where a subtle nonce-accounting
mistake would be hardest to see. It would also fight the paper's own
two-phase discipline: phase one is supposed to be a bulk snapshot that
releases the training loop as fast as possible, not a snapshot
interleaved with AEAD.

So the composition here is:

  phase one   DCP writes plaintext into a staging directory that lives
              INSIDE the trust domain (a tmpfs mount, so plaintext never
              touches a persistent device), and the training loop is
              released as soon as that returns.
  phase two   SealPoint splits each produced file into shards, then
              seals, digests, uploads, manifests, and appends (pipeline.py).

On recovery the mirror image: verify + unseal every shard back into a
fresh in-TD staging directory, then hand DCP's `FileSystemReader` that
plaintext directory so DCP performs load-time re-sharding exactly as it
would from an ordinary checkpoint. DCP therefore never learns that
anything was sealed, and SealPoint never re-implements re-sharding.

The shard index that binds each nonce and AAD is the position of the
chunk in a SORTED listing of the staging directory, read file by file
and, within a file, front to back. Sorting makes the mapping
deterministic and reproducible across processes and platforms, which
matters because that index is a cryptographic input, not a cosmetic
detail.

Why a file is CHUNKED rather than sealed whole
----------------------------------------------------------------------
One AEAD invocation accepts at most ``crypto.AEAD_MAX_SHARD_BYTES``,
which is 2 GiB, and DCP writes one file per rank. Treating each file as
one shard therefore made the largest shard the whole per-rank state and
put a hard 2 GiB ceiling on a system whose target configuration is
21 GiB per rank: that configuration could not commit at all. The ceiling
belongs to the dependency rather than to AES-GCM-SIV, which admits about
64 GiB per invocation (see the constant's comment).

Each file is therefore split into consecutive chunks of at most
``DEFAULT_CHUNK_BYTES``, and each chunk is one shard with its own index,
nonce, AAD, and ciphertext digest. Nothing in the protocol resists this.
The manifest already carries an arbitrary shard count and a Merkle root
over whatever shards exist, and recovery already verifies every shard
independently. What the layout must now carry is the mapping from shards
back to files, because that mapping is no longer the identity.

Two properties here are load-bearing:

* **Shard indices stay globally unique within a commit.** The nonce is
  (step, shard_index), so a repeated index under one incarnation key is
  a nonce reuse rather than a bookkeeping slip. ``_plan_chunks`` asserts
  that the planned index set is exactly ``range(n)`` instead of trusting
  its own arithmetic.
* **A file reassembles to its exact original length.** Reassembly is
  where a silent corruption would hide, so the recorded length is
  re-checked against the concatenation actually built, per file.

The multi-rank fragment path derives each global shard index injectively from
``(rank, world_size, local_index)``. The derivation is internal to the commit
pipeline, so data-dependent and unequal per-rank shard counts cannot make two
ranks reuse a ``(step, shard_index)`` nonce.

torch is imported lazily inside the functions that need it, so that
crypto/manifest/anchor/recovery -- and their tests -- remain importable
on a machine with no torch installed.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

from .anchor import Anchor
from .crypto import AEAD_MAX_SHARD_BYTES, Sealer
from .pipeline import CommitResult, commit
from .recovery import RecoveredState, recover, recover_group
from .store import ObjectStore

# Largest plaintext put into one shard. Deliberately well below
# AEAD_MAX_SHARD_BYTES rather than one byte under it: the limit applies to
# the plaintext, the tag adds bytes on top, and a default sitting on a hard
# cliff is a defect waiting for the next rounding change. 1 GiB also keeps
# the shard count modest (21 shards for the paper's 21 GiB per-rank state,
# against a 2**32 index space) and each shard's seal, digest, and upload
# large enough to amortise its own overhead.
DEFAULT_CHUNK_BYTES = 1024 ** 3

# Where plaintext staging lives. On a confidential VM this MUST be a
# memory-backed mount inside the trust domain: plaintext training state
# is exactly what the threat model says never reaches operator-visible
# storage. /dev/shm is tmpfs on Linux; the default is overridable for
# tests and for machines without it.
DEFAULT_STAGING_ROOT = "/dev/shm/sealpoint-staging"


def _staging_root(explicit: str | None) -> str:
    if explicit:
        return explicit
    if os.path.isdir("/dev/shm"):
        return DEFAULT_STAGING_ROOT
    # Fallback for local development (Windows/macOS): a temp directory.
    # NOT acceptable in deployment -- see the module docstring.
    import tempfile
    return os.path.join(tempfile.gettempdir(), "sealpoint-staging")


def _ordered_shard_files(directory: str) -> list[str]:
    """Deterministic shard ordering: sorted relative paths.

    The position in this list IS the shard_index bound into the nonce and
    the AAD, so the ordering must be stable across processes, platforms,
    and reruns. Sorting the relative paths gives that; directory listing
    order does not.
    """
    names = []
    for root, _dirs, files in os.walk(directory):
        for f in files:
            names.append(os.path.relpath(os.path.join(root, f), directory))
    return sorted(names)


def _plan_chunks(directory: str, names: list[str],
                 chunk_bytes: int) -> list[dict]:
    """Map sorted file names onto consecutive global shard-index ranges.

    Returns one record per file: its relative name, its plaintext length,
    the global index of its first chunk, and how many chunks it has. That
    list is what the manifest carries as ``file_chunks``, and it is what
    lets recovery rebuild the directory DCP expects.

    A zero-length file gets exactly one empty shard rather than none, so
    every file the snapshot contained is recreated on recovery and no file
    owns an empty index range. DCP is not known to emit one; the case is
    handled because "no shards for this file" would otherwise be a silent
    hole in the layout rather than a loud failure.
    """
    if chunk_bytes < 1:
        raise ValueError("chunk_bytes must be positive")
    if chunk_bytes > AEAD_MAX_SHARD_BYTES:
        raise ValueError(
            f"chunk_bytes {chunk_bytes} exceeds the {AEAD_MAX_SHARD_BYTES}-"
            "byte limit one AEAD invocation accepts, which is the whole "
            "reason chunking exists")
    plan: list[dict] = []
    next_index = 0
    for rel in names:
        size = os.path.getsize(os.path.join(directory, rel))
        count = max(1, (size + chunk_bytes - 1) // chunk_bytes)
        plan.append({"name": rel, "bytes": size,
                     "first_index": next_index, "chunks": count})
        next_index += count
    # Uniqueness is a SECURITY property here, not a tidiness one: the nonce
    # is (step, shard_index), so a repeated index within one incarnation is
    # a nonce reuse. Assert the planned set is exactly range(next_index)
    # rather than trusting the arithmetic above to be right by construction.
    planned = [i for rec in plan
               for i in range(rec["first_index"],
                              rec["first_index"] + rec["chunks"])]
    if sorted(planned) != list(range(next_index)):
        raise RuntimeError(
            "chunk plan does not cover a contiguous shard-index range "
            "exactly once; refusing rather than risking nonce reuse")
    return plan


def _read_chunks(directory: str, plan: list[dict],
                 chunk_bytes: int) -> list[bytes]:
    """Read every planned chunk, in global shard-index order.

    Re-checks each file against its plan. The plan was built from a stat
    call and the bytes are read afterwards, so a file that changed in
    between would otherwise produce a shard set that disagrees with the
    layout the manifest is about to anchor.
    """
    shards: list[bytes] = []
    for rec in plan:
        pieces, total = 0, 0
        with open(os.path.join(directory, rec["name"]), "rb") as f:
            while True:
                buf = f.read(chunk_bytes)
                if not buf:
                    break
                shards.append(buf)
                pieces += 1
                total += len(buf)
        if pieces == 0:                     # zero-length file, see _plan_chunks
            shards.append(b"")
            pieces = 1
        if pieces != rec["chunks"] or total != rec["bytes"]:
            raise RuntimeError(
                f"{rec['name']} read as {pieces} chunk(s) / {total} bytes but "
                f"was planned as {rec['chunks']} / {rec['bytes']}: the staging "
                "file changed after the plan was built")
    return shards


def _restore_files(directory: str, shards: list[bytes], plan: list[dict],
                   chunk_bytes: int | None = None) -> None:
    """Rebuild the plaintext directory DCP will read, from recovered shards.

    Every check below detects a bug, not an attack. The layout lives inside
    the manifest, whose digest the ledger anchored and which recovery has
    already verified, so an adversary holding only the object store cannot
    present a layout that disagrees with its own shard set. A version skew
    between the code that wrote a commit and the code that reads it can, and
    that is why the recorded length is re-checked rather than assumed.

    On ``chunk_bytes``, which is optional because reassembly does not need it
    -----------------------------------------------------------------------
    The chunk boundaries are implicit in the shard lengths, so concatenating
    a file's chunks in index order reproduces the file whatever size it was
    split at. Nor could a REORDERING slip past the length check by swapping
    two equal-length chunks: the AAD binds the shard index, so a chunk
    presented at any index other than its own fails authenticated decryption
    in `recovery.recover` long before it reaches this function. Indices are
    positions here rather than a lookup because the contiguity check below
    proves the plan covers `range(len(shards))` from zero.

    What `chunk_bytes` does buy, when the layout recorded it, is one further
    check against a FUTURE WRITER BUG that the length alone would miss: a
    writer that emitted a file's chunks in the wrong order, short chunk
    first, would reassemble to the right length and the wrong bytes. Since
    every chunk but the last must be exactly `chunk_bytes` by construction,
    asserting it costs nothing and closes that gap. It stays optional
    because commits written before chunking existed do not record it.
    """
    if chunk_bytes is not None and chunk_bytes < 1:
        raise RuntimeError(
            f"manifest layout records a chunk size of {chunk_bytes}")
    covered = 0
    for rec in plan:
        first, count = rec["first_index"], rec["chunks"]
        if count < 1 or first < 0:
            raise RuntimeError(
                f"manifest layout gives {rec['name']} {count} chunk(s) from "
                f"index {first}")
        if first != covered:
            raise RuntimeError(
                f"manifest layout starts {rec['name']} at shard {first} but "
                f"the preceding files end at {covered}: the layout does not "
                "describe one contiguous shard range")
        if first + count > len(shards):
            raise RuntimeError(
                f"manifest layout needs shard {first + count - 1} for "
                f"{rec['name']} but only {len(shards)} shard(s) were "
                "recovered")
        if chunk_bytes is not None:
            # Every chunk but the last is full, by construction in
            # _plan_chunks. See this function's docstring for the writer bug
            # this closes and why the length check alone would not.
            for k, part in enumerate(shards[first:first + count - 1]):
                if len(part) != chunk_bytes:
                    raise RuntimeError(
                        f"shard {first + k} of {rec['name']} is {len(part)} "
                        f"bytes, but every chunk but the last must be the "
                        f"recorded chunk size {chunk_bytes}")
            last = shards[first + count - 1]
            if len(last) > chunk_bytes:
                raise RuntimeError(
                    f"final shard {first + count - 1} of {rec['name']} is "
                    f"{len(last)} bytes, above the recorded chunk size "
                    f"{chunk_bytes}")
        blob = b"".join(shards[first:first + count])
        if len(blob) != rec["bytes"]:
            raise RuntimeError(
                f"{rec['name']} reassembled to {len(blob)} bytes from "
                f"{count} chunk(s), but the manifest layout records "
                f"{rec['bytes']}")
        path = os.path.join(directory, rec["name"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(blob)
        covered = first + count
    if covered != len(shards):
        raise RuntimeError(
            f"manifest layout accounts for {covered} shard(s) but "
            f"{len(shards)} were recovered")


@dataclass(frozen=True)
class SealedCheckpointResult:
    commit: CommitResult
    shard_count: int
    plaintext_bytes: int
    # Sealed (ciphertext) sizes are deliberately NOT measured here: doing
    # so would mean sealing twice. The authoritative per-shard ciphertext
    # sizes are already recorded in the manifest the commit anchored, so
    # the benchmark harness reads them from there.


def phase_one_snapshot(state_dict: dict, job_id: str, incarnation: int,
                       step: int, *, staging_root: str | None = None,
                       tag: str | None = None,
                       chunk_bytes: int | None = None):
    """Phase one alone: DCP snapshot to staging, returned as a Snapshot.

    Split out from ``save_sealed`` because the two phases have different
    owners. Phase one is the part the training thread waits for, so its
    duration is the stall an overhead measurement attributes to
    checkpointing; phase two runs off the training thread and its duration is
    a background cost. A benchmark that wants to submit phase two to
    ``async_commit.CommitScheduler`` needs the boundary as a value it can
    hold, and open-coding the snapshot a second time in the benchmark is how
    the two copies drift until one of them seals a different byte range than
    the other.

    ``chunk_bytes`` caps one shard's plaintext and defaults to
    ``DEFAULT_CHUNK_BYTES``. Lowering it is how chunking is exercised on a
    small state, which is cheaper and far more controllable than raising the
    state size until a file crosses the AEAD limit.

    ``tag`` distinguishes concurrent callers that share a filesystem. Pass the
    rank whenever more than one rank runs on one host: without it every rank
    computes the same staging path, and the pre-clean below deletes the
    directory another rank is in the middle of writing. That is a corruption
    race, not a tidiness problem, and it does not appear in a single-rank run.

    Returns (Snapshot, staging_dir). The caller owns the directory and MUST
    remove it once phase two has consumed the bytes: it holds plaintext
    training state, which the threat model says never outlives the trust
    domain's memory any longer than it must.
    """
    import torch.distributed.checkpoint as dcp  # lazy: see module docstring
    from .async_commit import Snapshot           # local: avoids a cycle

    root = _staging_root(staging_root)
    name = f"{job_id}-i{incarnation}-t{step}"
    if tag is not None:
        name = f"{name}-{tag}"
    stage = os.path.join(root, name)
    if os.path.exists(stage):
        shutil.rmtree(stage)
    os.makedirs(stage, exist_ok=True)

    dcp.save(state_dict, storage_writer=dcp.FileSystemWriter(stage))

    names = _ordered_shard_files(stage)
    if not names:
        shutil.rmtree(stage, ignore_errors=True)
        raise RuntimeError("DCP produced no files to seal")
    chunk = DEFAULT_CHUNK_BYTES if chunk_bytes is None else chunk_bytes
    plan = _plan_chunks(stage, names, chunk)
    shards = _read_chunks(stage, plan, chunk)

    # The layout metadata DCP needs at load time is carried by the files
    # themselves (.metadata is one of the shards); what the manifest layout
    # records is the mapping back to file names, so recovery can reconstruct
    # the directory DCP expects. `world_size_at_save` counts FILES, which is
    # what it has always meant; it is not the shard count once a file chunks.
    layout = {"dcp_files": names, "world_size_at_save": len(names)}
    if len(shards) != len(names):
        # Recorded only when chunking actually split something, so a commit
        # that needed no chunking is byte for byte the commit this code
        # produced before chunking existed. That keeps every manifest and
        # every measurement already recorded reproducible, and keeps those
        # commits recovering through the same path they always did. The keys
        # cannot be stripped by an adversary holding the object store: the
        # layout sits inside the manifest whose digest the ledger anchored.
        layout["chunk_bytes"] = chunk
        layout["file_chunks"] = plan
    return Snapshot(step=step, shards=shards, layout=layout), stage


def save_sealed(state_dict: dict, sealer: Sealer, store: ObjectStore,
                anchor: Anchor, step: int, *,
                staging_root: str | None = None,
                keep_staging: bool = False,
                chunk_bytes: int | None = None) -> SealedCheckpointResult:
    """Phase one (DCP snapshot) then phase two (seal/upload/anchor).

    `state_dict` is the DCP-style state dict for this rank set. Returns
    once the commit is anchored; the caller's training loop should have
    been released after phase one, which in an async deployment means
    calling this from the checkpoint thread while training continues.
    """
    snap, stage = phase_one_snapshot(state_dict, sealer.job_id,
                                     sealer.incarnation, step,
                                     staging_root=staging_root,
                                     chunk_bytes=chunk_bytes)
    try:
        result = commit(sealer, store, anchor, step=step, shards=snap.shards,
                        layout=snap.layout)
        return SealedCheckpointResult(
            commit=result,
            shard_count=len(snap.shards),
            plaintext_bytes=sum(len(s) for s in snap.shards),
        )
    finally:
        if not keep_staging and os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)


def load_sealed(state_dict: dict, job_key: bytes, job_id: str,
                membership: tuple[str, ...],
                attestation_digests: tuple[str, ...],
                anchor: Anchor, store: ObjectStore, *,
                staging_root: str | None = None,
                keep_staging: bool = False) -> RecoveredState:
    """Recover: Algorithm 2, then DCP load-time re-sharding.

    Refuses (raises RollbackRefused) before any plaintext is written to
    staging if the anchored-freshness or integrity checks fail --
    SealPoint never degrades to loading unanchored state.
    """
    # Algorithm 2 in full. Raises RollbackRefused on any refusal case.
    recovered = recover(job_key, job_id, membership, attestation_digests,
                        anchor, store)

    return _load_recovered(state_dict, job_id, recovered,
                           staging_root=staging_root,
                           keep_staging=keep_staging)


def _restore_stage(root: str, job_id: str, incarnation: int,
                   rank: int | None = None) -> str:
    """Rank-specific restore path for a shared-host distributed recovery."""
    name = f"{job_id}-restore-i{incarnation}"
    if rank is not None:
        name = f"{name}-rank{rank}"
    return os.path.join(root, name)


def _load_recovered(state_dict: dict, job_id: str,
                    recovered: RecoveredState, *,
                    staging_root: str | None,
                    keep_staging: bool,
                    rank: int | None = None) -> RecoveredState:
    import torch.distributed.checkpoint as dcp  # lazy: see module docstring

    stage = _prepare_recovered(job_id, recovered,
                               staging_root=staging_root, rank=rank)
    try:
        dcp.load(state_dict, storage_reader=dcp.FileSystemReader(stage))
        return recovered
    finally:
        if not keep_staging and os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)


def _prepare_recovered(job_id: str, recovered: RecoveredState, *,
                       staging_root: str | None,
                       rank: int | None = None) -> str:
    """Reconstruct DCP files but do not enter the DCP collective."""
    root = _staging_root(staging_root)
    stage = _restore_stage(root, job_id, recovered.incarnation, rank)
    if os.path.exists(stage):
        shutil.rmtree(stage)
    os.makedirs(stage, exist_ok=True)

    try:
        plan = recovered.layout.get("file_chunks")
        if not plan:
            # No chunked layout: either a commit written before chunking
            # existed, or one small enough that no file needed splitting.
            # Both mean one shard per file in the recorded order. Synthesised
            # into the same shape so there is a single reassembly
            # implementation and both paths get its checks.
            names = recovered.layout.get("dcp_files")
            if not names or len(names) != len(recovered.shards):
                raise RuntimeError(
                    "manifest layout does not describe the recovered shard set")
            plan = [{"name": rel, "bytes": len(blob), "first_index": i,
                     "chunks": 1}
                    for i, (rel, blob) in enumerate(zip(names,
                                                        recovered.shards))]
        _restore_files(stage, recovered.shards, plan,
                       recovered.layout.get("chunk_bytes"))

        return stage
    except Exception:
        if os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)
        raise


def load_sealed_group(state_dict: dict, job_key: bytes, job_id: str,
                      membership: tuple[str, ...],
                      attestation_digests: tuple[str, ...],
                      anchor: Anchor, store: ObjectStore, *,
                      staging_root: str | None = None,
                      keep_staging: bool = False,
                      process_group=None) -> RecoveredState:
    """Collective DCP recovery with one rank-0 admission for the group.

    ``recover_group`` converges every rank on one receipt-bearing decision and
    on a unanimous verification result before this function writes plaintext or
    enters DCP load.  Rank-specific staging paths prevent same-host ranks from
    deleting or overwriting one another's reconstructed checkpoint files.
    """
    import torch.distributed as dist  # lazy: see module docstring

    import torch.distributed.checkpoint as dcp  # lazy: see module docstring

    recovered = recover_group(
        job_key, job_id, membership, attestation_digests, anchor, store,
        process_group=process_group)
    rank = dist.get_rank(process_group)
    world = dist.get_world_size(process_group)
    stage = None
    try:
        stage = _prepare_recovered(job_id, recovered,
                                   staging_root=staging_root, rank=rank)
        status = {"ok": True, "rank": rank}
    except Exception as exc:
        status = {"ok": False, "rank": rank,
                  "error": f"{type(exc).__name__}: {exc}"}

    statuses: list[object] = [None] * world
    dist.all_gather_object(statuses, status, group=process_group)
    failures = sorted((s for s in statuses if not s.get("ok")),
                      key=lambda s: s["rank"])
    if failures:
        if stage and os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)
        first = failures[0]
        from .recovery import RollbackRefused
        raise RollbackRefused(
            f"group recovery staging refused at rank {first['rank']}: "
            f"{first['error']}")

    assert stage is not None
    try:
        # No rank enters DCP until every rank reconstructed and checked staging.
        dcp.load(state_dict, storage_reader=dcp.FileSystemReader(stage),
                 process_group=process_group)
        return recovered
    finally:
        if not keep_staging and os.path.exists(stage):
            shutil.rmtree(stage, ignore_errors=True)
