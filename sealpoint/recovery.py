"""Recovery and admission (Algorithm 2 in the paper).

Recovery begins with a WRITE: the group appends an admission record and
takes everything it needs from the verified receipt -- proof of the true
head (no bare head read; a bare read is replayable), serialization of
concurrent recoveries, the epoch increment, and the incarnation number
under which the NEW incarnation will seal.

The load path is a refusal predicate, not a best effort: any mismatch
between the anchored digest, the manifest, the shard tags, and the Merkle
root refuses -- SealPoint never degrades to accepting unanchored state.

Key-derivation subtlety surfaced by this implementation (now also stated
in the paper's Section 4 manifest description): the commit record carries
(H(M), t, e) but not the SEALING incarnation, so the manifest itself
records seal_incarnation; the unsealing key is derived from the verified
manifest's (epoch, seal_incarnation), while the NEW incarnation's sealing
key is derived from the receipt's index. Both derive from K_J, which only
attested workers hold.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from .anchor import AdmissionRecord, Anchor, Receipt, latest_commit, latest_epoch
from .crypto import Sealer
from .manifest import Manifest, ShardEntry, merkle_root
from .sealpool import SealPool
from .store import ObjectStore

# Below this much ciphertext, unseal serially: a worker pool costs a few
# hundred milliseconds to spin up, which is more than serial unsealing of a
# small state costs at the measured 507.9 MiB/s. 256 MiB serial is about
# 0.5 s, so the pool starts paying for itself around here and the choice is
# not delicate either side of it.
_POOL_MIN_BYTES = 256 * 1024 * 1024


class RollbackRefused(Exception):
    """Recovery hit the refusal predicate. The message names the exact
    check that failed; the adversarial harness asserts on these."""


@dataclass(frozen=True)
class RecoveredState:
    shards: list[bytes]          # plaintext shards, shard-index order
    step: int                    # step of the accepted commit
    old_epoch: int               # epoch the accepted commit was sealed in
    new_epoch: int               # epoch this admission opened
    incarnation: int             # iota for the NEW incarnation
    new_sealer: Sealer           # sealer for the new incarnation
    layout: dict


@dataclass(frozen=True)
class RecoveryDecision:
    """Receipt-bearing recovery cut selected by the admission coordinator.

    The decision is safe to broadcast because every rank re-verifies ``receipt``
    against its own pinned anchor view and recomputes every other field from the
    receipt-proven prefix before accepting it.  Rank 0 coordinates the single
    append; it is not a new freshness authority.
    """

    admission: AdmissionRecord
    receipt: Receipt
    manifest_digest_hex: str
    step: int
    seal_epoch: int
    new_epoch: int
    incarnation: int


def recover(job_key: bytes, job_id: str, membership: tuple[str, ...],
            attestation_digests: tuple[str, ...], anchor: Anchor,
            store: ObjectStore, *,
            unseal_workers: int | None = None) -> RecoveredState:
    """Algorithm 2, line by line. Raises RollbackRefused on any failure.

    `job_key` is supplied at entry. The protocol places release after the
    receipt/history/manifest checks, but this rank-local API does not implement
    that orchestration or attestation gate; callers in the measured deployment
    obtain K_J through IAM before entering this function.

    `unseal_workers` sizes the unsealing pool: None auto-sizes it, and 1
    forces the serial path, which exists so the two can be measured
    against each other rather than only projected.
    """
    decision, manifest = _admit_and_select(
        job_id, membership, attestation_digests, anchor, store)
    return _materialize_decision(job_key, job_id, decision, manifest, store,
                                 unseal_workers)


def admit_and_select(job_id: str, membership: tuple[str, ...],
                     attestation_digests: tuple[str, ...], anchor: Anchor,
                     store: ObjectStore) -> RecoveryDecision:
    """Append one admission and return its independently verifiable decision."""
    decision, _manifest = _admit_and_select(
        job_id, membership, attestation_digests, anchor, store)
    return decision


def _admit_and_select(job_id: str, membership: tuple[str, ...],
                      attestation_digests: tuple[str, ...], anchor: Anchor,
                      store: ObjectStore) -> tuple[RecoveryDecision, Manifest]:
    # A <- (J, W, attestation digests); (n, rho) <- LedgerAppend(A)
    #
    # The admission record carries the epoch it opens. We compute that
    # epoch from an UNTRUSTED pre-read, append, and then re-verify under
    # the receipt-proven prefix that our record is the latest and its
    # epoch is the successor of every earlier one -- refusing on any race
    # or staleness. The pre-read is never a freshness source; the receipt
    # is. (A deployment CCF/Nimble app enforces the successor epoch
    # transactionally server-side, removing the race branch entirely.)
    pre_read = _untrusted_epoch_guess(anchor)
    # Fresh per-recovery challenge: what makes this append unreplayable.
    # See the AdmissionRecord docstring in anchor.py for the attack this
    # closes (a replayed receipt from an earlier admission would otherwise
    # drive the group to a stale commit against an honest ledger).
    challenge = secrets.token_hex(32)
    record = AdmissionRecord(job_id=job_id, membership=membership,
                             attestation_digests=attestation_digests,
                             epoch=pre_read + 1, challenge=challenge)
    n_receipt = anchor.append(record)

    return _derive_decision(record, n_receipt, anchor, store)


def _derive_decision(record: AdmissionRecord, n_receipt: Receipt,
                     anchor: Anchor,
                     store: ObjectStore) -> tuple[RecoveryDecision, Manifest]:
    """Verify a receipt/prefix and derive the unique recovery cut it proves."""

    # "if rho does not verify against the pinned service identity: refuse"
    if not anchor.verify_receipt(n_receipt):
        raise RollbackRefused(
            "receipt failed verification against pinned service identity")

    prefix = anchor.proven_prefix(n_receipt)
    if not prefix:
        raise RollbackRefused(
            "receipt proves an empty history rather than this recovery's "
            "admission")

    # The proven prefix must end in EXACTLY the record we just submitted,
    # challenge included -- not merely in "some admission for this job".
    # This is the check that defeats receipt replay (G3 case ii): only the
    # true append of our freshly-challenged record yields such a prefix.
    own = prefix[-1]["record"]
    if own != record.to_obj():
        raise RollbackRefused(
            "proven prefix does not end with this recovery's own admission "
            "record (stale or replayed receipt)")

    # epoch <- successor of the epoch in the latest anchored record
    prior_best = latest_epoch(prefix[:-1])
    new_epoch = prior_best + 1
    if own["epoch"] != new_epoch:
        raise RollbackRefused(
            "admission epoch raced another recovery; refusing rather than "
            "adopting an equivocal epoch")

    # iota <- n
    incarnation = n_receipt.index

    # (d, t, .) <- latest commit record in the prefix proven by rho
    commit_rec = latest_commit(prefix)
    if commit_rec is None:
        raise RollbackRefused("no anchored commit exists for this job")
    d_hex, step = commit_rec["manifest_digest"], commit_rec["step"]
    seal_epoch = commit_rec["epoch"]

    # M <- fetch from object store; if H(M) != d: refuse
    try:
        raw = store.get(f"{record.job_id}/manifests/{d_hex}.manifest")
    except KeyError:
        raise RollbackRefused("anchored manifest missing from object store")
    if hashlib.sha256(raw).hexdigest() != d_hex:
        raise RollbackRefused("manifest digest does not match anchored digest")
    try:
        m = Manifest.from_canonical_bytes(raw)
    except ValueError as e:
        raise RollbackRefused(f"manifest internally inconsistent: {e}")
    if (m.job_id != record.job_id or m.step != step
            or m.epoch != seal_epoch):
        raise RollbackRefused("manifest fields disagree with commit record")

    decision = RecoveryDecision(
        admission=record,
        receipt=n_receipt,
        manifest_digest_hex=d_hex,
        step=step,
        seal_epoch=seal_epoch,
        new_epoch=new_epoch,
        incarnation=incarnation,
    )
    return decision, m


def recover_decision(job_key: bytes, job_id: str, decision: RecoveryDecision,
                     anchor: Anchor, store: ObjectStore, *,
                     unseal_workers: int | None = None) -> RecoveredState:
    """Re-verify and materialize a coordinator's receipt-bearing decision."""
    derived, manifest = _derive_decision(
        decision.admission, decision.receipt, anchor, store)
    if derived != decision:
        raise RollbackRefused(
            "broadcast recovery decision disagrees with its receipt-proven "
            "history")
    if decision.admission.job_id != job_id:
        raise RollbackRefused("broadcast recovery decision names another job")
    return _materialize_decision(job_key, job_id, decision, manifest, store,
                                 unseal_workers)


def _materialize_decision(job_key: bytes, job_id: str,
                          decision: RecoveryDecision, m: Manifest,
                          store: ObjectStore,
                          unseal_workers: int | None) -> RecoveredState:
    """Fetch, authenticate, and unseal the manifest-selected shard set."""
    # K_iota_seal for UNSEALING (from the verified manifest's coordinates)
    unsealer = Sealer(job_key, job_id, m.epoch, m.seal_incarnation)
    # K_iota for the NEW incarnation's future sealing
    new_sealer = Sealer(job_key, job_id, decision.new_epoch,
                        decision.incarnation)

    # fetch the sealed shards M names; verify every tag and the root r
    entries = sorted(m.shards, key=lambda s: s.index)
    ciphertexts: list[bytes] = []
    leaves: list[bytes] = []
    for entry in entries:
        try:
            c = store.get(entry.name)
        except KeyError:
            raise RollbackRefused(f"shard missing: {entry.name}")
        # ONE digest pass per shard. The per-shard check and the Merkle
        # leaf are the same SHA-256 over the same bytes, and this used to
        # compute both, which cost a second full pass over the state: 14 s
        # per 21 GiB at the measured 1514.4 MiB/s, for nothing.
        leaf = hashlib.sha256(c).digest()
        if leaf.hex() != entry.digest_hex:
            raise RollbackRefused(
                f"shard digest mismatch (foreign or modified): {entry.name}")
        ciphertexts.append(c)
        leaves.append(leaf)
    if merkle_root(leaves).hex() != m.root_hex():
        raise RollbackRefused("Merkle root mismatch over fetched shard set")

    plaintexts = _unseal_all(unsealer, job_key, m.step, entries, ciphertexts,
                             unseal_workers)

    # load via DCP re-sharding at |W| happens in storage.py; here we hand
    # back the verified plaintext shards and the new incarnation's sealer.
    return RecoveredState(shards=plaintexts, step=m.step, old_epoch=m.epoch,
                          new_epoch=decision.new_epoch,
                          incarnation=decision.incarnation,
                          new_sealer=new_sealer, layout=dict(m.layout))


def recover_group(job_key: bytes, job_id: str, membership: tuple[str, ...],
                  attestation_digests: tuple[str, ...], anchor: Anchor,
                  store: ObjectStore, *, unseal_workers: int | None = None,
                  process_group=None) -> RecoveredState:
    """One rank-0 admission, one verified decision, and collective refusal.

    Every rank must call this function in the same collective order.  Rank 0
    performs the only append.  All ranks re-verify its receipt-bearing decision,
    and no rank returns recovered state unless every rank reports success.
    """
    import torch.distributed as dist  # lazy: core recovery has no torch dependency

    rank = dist.get_rank(process_group)
    world = dist.get_world_size(process_group)
    proposal = (job_id, tuple(membership), tuple(attestation_digests))
    proposals: list[object] = [None] * world
    dist.all_gather_object(proposals, proposal, group=process_group)

    envelope: dict | None = None
    if rank == 0:
        try:
            if len(membership) != world:
                raise RollbackRefused(
                    f"membership has {len(membership)} entries for world size "
                    f"{world}")
            if len(attestation_digests) != world:
                raise RollbackRefused(
                    "attestation-digest count does not match world size")
            if any(p != proposals[0] for p in proposals[1:]):
                raise RollbackRefused(
                    "ranks proposed different recovery membership or evidence")
            envelope = {
                "ok": True,
                "decision": admit_and_select(
                    job_id, membership, attestation_digests, anchor, store),
            }
        except Exception as exc:  # every rank must reach the broadcast
            envelope = {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }

    box = [envelope]
    dist.broadcast_object_list(box, src=0, group=process_group)
    envelope = box[0]
    if not envelope or not envelope.get("ok"):
        reason = (envelope or {}).get("error", "coordinator returned no decision")
        raise RollbackRefused(f"group recovery refused: {reason}")

    recovered: RecoveredState | None = None
    local_status: dict
    try:
        decision = envelope["decision"]
        if decision.admission.to_obj() != {
                "type": "admission", "job_id": job_id,
                "membership": list(membership),
                "attestation_digests": list(attestation_digests),
                "epoch": decision.admission.epoch,
                "challenge": decision.admission.challenge}:
            raise RollbackRefused(
                "broadcast admission disagrees with this rank's proposal")
        recovered = recover_decision(
            job_key, job_id, decision, anchor, store,
            unseal_workers=unseal_workers)
        local_status = {"ok": True, "rank": rank}
    except Exception as exc:  # converge before any caller enters DCP load
        local_status = {
            "ok": False,
            "rank": rank,
            "error": f"{type(exc).__name__}: {exc}",
        }

    statuses: list[object] = [None] * world
    dist.all_gather_object(statuses, local_status, group=process_group)
    failures = sorted((s for s in statuses if not s.get("ok")),
                      key=lambda s: s["rank"])
    if failures:
        first = failures[0]
        raise RollbackRefused(
            f"group recovery refused at rank {first['rank']}: {first['error']}")
    assert recovered is not None
    return recovered


def _unseal_all(unsealer: Sealer, job_key: bytes, step: int,
                entries: list[ShardEntry], ciphertexts: list[bytes],
                workers: int | None) -> list[bytes]:
    """Unseal a commit's shards, in parallel when there is enough of them.

    The refusal predicate stays here rather than in the pool: a shard that
    fails authenticated decryption refuses recovery by name, exactly as
    Algorithm 2 says, whichever path computed it.

    Lifetime note. The commit pool is created once per job because process
    startup dominates a small payload (see `sealpool`). Recovery is
    different: it runs once per incarnation, so the pool is created here
    and closed immediately, and its startup is charged honestly to the
    recovery it serves.
    """
    total = sum(len(c) for c in ciphertexts)
    if workers == 1 or total < _POOL_MIN_BYTES:
        out: list[bytes] = []
        for entry, c in zip(entries, ciphertexts):
            try:
                out.append(unsealer.unseal(step, entry.index, c))
            except Exception:
                raise RollbackRefused(
                    f"shard failed authenticated decryption: {entry.name}")
        return out

    items = [(entry.index, c) for entry, c in zip(entries, ciphertexts)]
    with SealPool(unsealer, workers=workers, job_key=job_key) as pool:
        results = pool.unseal_all(step, items)
    for entry, plaintext in zip(entries, results):
        if plaintext is None:
            raise RollbackRefused(
                f"shard failed authenticated decryption: {entry.name}")
    return [p for p in results if p is not None]


def _untrusted_epoch_guess(anchor: Anchor) -> int:
    """Pre-read of the latest epoch used only to WRITE the admission
    record; the value is re-verified against the receipt-proven prefix in
    recover() and a mismatch refuses. Never a freshness source."""
    # Each realization answers for itself: reading a local file's lines is not
    # a capability a network anchor has. This used to call LocalFileAnchor's
    # private `_read_lines` and swallow the AttributeError from every other
    # realization, which meant a live CCF anchor always guessed -1 and asked
    # to open epoch 0 however many epochs the ledger already held.
    return anchor.latest_epoch_hint()
