"""Adversarial harness for RQ4 (see TEE_Aligned_Confidential_FSDP_wip.md §8).

    "RQ4: Adversarial harness: host-level rollback restore refused 100
     percent by SEALPOINT, accepted 100 percent by the freshness-free
     baseline; measure time-to-refusal and false-refusal rate under
     commit/eviction races; include the nonce-harvest run (eviction forced
     between upload and anchor; re-executed steps must seal under a
     distinct incarnation key) and the cloned-ledger equivocation run
     (stale-prefix ledger; admission must fail at the pinned-identity
     check before key release)."

Run:  python -m sealpoint.adversarial.harness      (from the SealPoint/ dir)

Output: a readable table on stdout and, by default,
`results_raw/adversarial_results.json` with one record per case plus the
run timestamp and sealpoint.__version__. Exit status is 0 only if SealPoint
met the expected security outcome for every gated case, so the harness can
gate CI.

`--out PATH` and `--force`
--------------------------
Files under `results_raw/` are committed evidence and are never overwritten,
so the harness refuses to write over an existing output file and exits 4
without running anything. That refusal exists because a run does not only
add records: it rewrites the provenance fields `run_timestamp_utc` and
`python_version`, and the values it replaces are not recoverable from the
file afterwards. On 2026-07-31 a run whose only purpose was to VERIFY that a
code change had not broken the harness overwrote a committed run recorded
under Python 3.11.9 with one under 3.14.6, and the file had to be restored
with `git checkout`.

  verify a change:   python -m sealpoint.adversarial.harness --out PATH
  replace evidence:  python -m sealpoint.adversarial.harness --force

Pass `--force` only when replacing the committed evidence is the point of
the run, and commit the new file as the evidence for whatever claim it now
supports.

WHAT THE HARNESS MODELS
-----------------------
The harness IS the operator of Section 3's threat model. It owns the object
store outright: it snapshots buckets, restores old objects, deletes shards,
flips bits, rewrites manifest pointers, and redirects workers to a cloned
ledger. It does not hold K_J and never touches the anchor's identity key --
those are the two things the threat model denies it.

Every case is executed twice, once against SealPoint and once against the
freshness-free baseline of `sections/04_design_pipeline.tex` ("Strawman 2:
sealed but unanchored"). The two systems get separate buckets holding the
same commit history over the same plaintexts, and the SAME operator action
is applied to each bucket, expressed in each system's own naming of "the
current checkpoint". For the freshness cases, the baseline is a FAIR
comparator, not a strawman: it
performs every integrity check SealPoint performs -- manifest
content-addressing, manifest internal consistency, per-shard SHA-256,
Merkle root over the fetched set, and AEAD tag verification under the
coordinate-binding AAD -- and differs in the relevant respect: it has no
anchor, so nothing tells it whether the manifest it was handed is the
newest one. Consequently the baseline correctly REFUSES the
integrity-class attacks (bit flip, deletion, cross-commit mixing) and
accepts every freshness-class attack; a comparator that failed the
integrity attacks would prove nothing about freshness. The nonce-harvest
case is deliberately orthogonal: its variant uses a long-lived key to expose
the key-schedule contrast. An unanchored design could instead derive a fresh
per-run salt, so that case is not evidence for the causal effect of anchoring.

A vulnerability this harness found, and the fix
-----------------------------------------------
Writing the replayed-admission-receipt scenario exposed a real hole in
`recovery.py`: it checked only that the receipt-proven prefix ended in
"some admission record for this job", never that the record was the one
it had just submitted. A network adversary -- explicitly in scope in
sections/05_design_recovery.tex -- could therefore replay the response of
an EARLIER admission append and drive a recovering group back to whatever
commit was latest at that time, a full rollback against an honest,
append-only ledger. Worse, the incarnation number came from the replayed
index, so the group re-derived a sealing key an earlier incarnation had
already used at the same (step, shard) coordinates, reopening the
(key, nonce) reuse channel that §4 claims to close by construction.

The paper's protocol was under-specified here, not just the code: with an
unchanged membership the replayed record was byte-identical to the fresh
one, so even an exact record-equality check could not have distinguished
them. The fix therefore adds a per-recovery random challenge to the
admission record and requires the proven prefix to end in exactly that
record; sections 05 and 06 were updated to match. The scenario is now a
GATED attack, and two regression tests in
`sealpoint/tests/test_core.py::TestG3FourCaseAnalysis` guard it.

THE ANCHOR-ROLLBACK CLASS (attack_class="anchor-rollback")
----------------------------------------------------------
Every scenario above attacks the object store, the manifest, or the
network. None attacks the anchor itself, and a supervisor review named
that omission precisely: the anchor is hosted by the operator the threat
model calls the adversary, so shrinking the rollback target from a
gigabyte checkpoint to a kilobyte ledger is not obviously a security gain
-- a small ledger on a counter-less TDX CVM is easier to revert, not
harder. `sealpoint/witness.py` answers with `QuorumAnchor` (k of n
members, refuse on any disagreement rather than take the majority), and
this class of scenario is the demonstration that the answer works and
the honest statement of where it stops working. Three scenarios, one
operator action -- "restore an anchor's disk image" -- and one variable,
how many anchors were restored and whether a quorum exists to compare
them:

  anchor_rollback_single_member    2-of-3 quorum, 1 member reverted
                                   -> DETECTED (AnchorDivergence). GATED.
  anchor_rollback_all_members      2-of-3 quorum, ALL 3 reverted
                                   -> NOT detected, and correctly so:
                                   the paper's comparator condition holds
                                   only while no controlled coalition can
                                   supply k agreeing replies. Reported as
                                   a STATED RESIDUAL, never as a
                                   refusal, never as a failure.
  single_anchor_rollback_baseline  1 anchor, no quorum, 1 reverted
                                   -> NOT detected. The COMPARATOR that
                                   isolates what the quorum buys, exactly
                                   as the freshness-free baseline
                                   isolates what the anchor buys.

Three rules keep these honest, and they are the reason the schema grew:

1. `scope`. Only `scope == "gated"` scenarios enter the gated outcome count
   and the exit status. The other two carry `expected_outcome="undetected"`
   and are printed and stored apart. They cannot be counted as refusals
   (`sealpoint_refused` is False), and they cannot be read as failures
   (the gate does not consider them, and the run asserts each one came
   out as the paper documents -- a residual that unexpectedly became a
   detection is a documentation defect and says so).
2. Availability is not security. `QuorumUnavailable` means too few
   members answered; it is recorded in `operational_error` and is NEVER
   a detection. Only `AnchorDivergence` (members disagree) and
   `RollbackRefused` are, and `detection_signal` records which fired.
3. `independent_domains`. A quorum spanning one trust domain proves
   nothing against this adversary, so every anchor-rollback record
   carries `QuorumAnchor.describe()`, including the domain count and its
   caveat. The scenarios below model the strongest rung of §10's ladder
   (three distinct domains); the paper's own testbed stands on the
   weakest (three zones of one provider = one domain) and the JSON says
   so in `deployment_note` rather than letting a reader assume otherwise.

The freshness-free baseline is not a meaningful comparator for this
class -- it has no anchor to roll back -- so these rows report `n/a` in
the baseline column instead of a vacuous "accepted".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import sealpoint  # noqa: E402
from sealpoint.anchor import (LocalFileAnchor, Receipt,  # noqa: E402
                              latest_commit)
from sealpoint.crypto import (Sealer, derive_incarnation_key,  # noqa: E402
                              make_nonce)
from sealpoint.manifest import (Manifest, ShardEntry,  # noqa: E402
                                merkle_root, shard_digest)
from sealpoint.pipeline import commit  # noqa: E402
from sealpoint.recovery import RollbackRefused, recover  # noqa: E402
from sealpoint.store import LocalDirStore, ObjectStore  # noqa: E402
from sealpoint.witness import (AnchorDivergence, QuorumAnchor,  # noqa: E402
                               QuorumUnavailable)

JOB = "job-sealpoint-rq4"
K_J = bytes(range(32))                     # stands for the KMS-released K_J
PINNED_IDENTITY = b"pinned-ledger-identity-key-00000"
CLONE_IDENTITY = b"cloned-ledger-identity-key-XXXXX"

# The commit history every scenario starts from: five anchored commits.
HISTORY_STEPS = [100, 200, 300, 400, 500]

# The anchor-rollback scenarios model the STRONGEST rung of the ladder in
# sections/10_discussion_conclusion.tex: one member per trust domain, the
# third outside every provider. The paper's own testbed stands on the
# weakest rung (three zones of one provider = one domain), which is what
# `independent_domains` exists to keep visible; DEPLOYMENT_NOTE travels
# with the results so the two are never confused.
QUORUM_DOMAINS = ("gcp-us-central1", "provider-b-eu-west",
                  "public-transparency-log")
DEPLOYMENT_NOTE = (
    "The anchor-rollback scenarios instantiate a 3-domain quorum (§10's "
    "strongest rung). The paper's measured testbed runs three n2d SEV-SNP "
    "nodes in three zones of ONE provider, i.e. independent_domains == 1, "
    "against which the all-members residual below is not a hypothetical. "
    "Read independent_domains on every record before quoting a detection.")

# How far back the operator winds an anchor's ledger: keep this many
# records, i.e. restore the disk image taken right after commit 2.
ROLLBACK_KEEP_RECORDS = 2

# scope values -- see the module docstring, rule 1.
SCOPE_GATED = "gated"                # expected outcome; exit status covers it
SCOPE_RESIDUAL = "stated-residual"   # documented out-of-scope for G3
SCOPE_COMPARATOR = "comparator"      # measures what the quorum buys


def _payload(step: int, index: int) -> bytes:
    """Deterministic stand-in for a rank-local sealed shard."""
    return f"weights|step={step}|shard={index}|".encode() + bytes(
        (step + index) % 251 for _ in range(64))


# ==========================================================================
# results record
# ==========================================================================

@dataclass
class AttackResult:
    """One adversarial run, as the evaluation section consumes it.

    sealpoint_refused
        True iff SealPoint denied the adversary its objective. For the
        rollback/integrity attacks that means recovery raised
        RollbackRefused. For the key-schedule attack (nonce harvest) there
        is nothing to refuse -- the objective is a reusable (key, nonce)
        pair -- so it means the harvest yielded none; `refusal_reason`
        states which sense applies. The field name is retained for backward
        compatibility with the committed result schema; for a key-schedule
        record it denotes a safe outcome, not a recovery refusal.
    baseline_accepted
        True iff the freshness-free comparator accepted the adversary's
        objective (stale state, or a reusable (key, nonce) pair).
    baseline_accepted_step
        The step the baseline loaded, when it accepted one. Recorded
        separately so the evaluation can distinguish "accepted genuinely
        stale state" (step < the true latest) from the vacuous case where
        the attack targets a mechanism the baseline does not have.
    """
    attack: str
    description: str
    sealpoint_refused: bool
    baseline_accepted: bool
    refusal_reason: str | None
    time_to_refusal_ms: float
    attack_class: str = "freshness"        # freshness | integrity | key-schedule
    detail: str = ""
    baseline_accepted_step: int | None = None
    true_latest_step: int | None = None

    # --- anchor-rollback class only (docstring rules 1-3) ---------------
    scope: str = SCOPE_GATED
    expected_outcome: str = "refused"      # refused | undetected
    detection_signal: str | None = None    # which exception fired, if any
    operational_error: str | None = None   # QuorumUnavailable etc: NOT a
                                           # detection, never a refusal
    independent_domains: int | None = None
    deployment_note: str = ""

    @property
    def matches_documentation(self) -> bool:
        """A residual that unexpectedly became a detection, or a gated
        attack that did not refuse, is a DOCUMENTATION defect. The run
        asserts this rather than silently reclassifying the outcome."""
        got = "refused" if self.sealpoint_refused else "undetected"
        return got == self.expected_outcome

    @property
    def baseline_accepted_stale_state(self) -> bool:
        return (self.baseline_accepted_step is not None
                and self.true_latest_step is not None
                and self.baseline_accepted_step < self.true_latest_step)


@dataclass
class HonestControl:
    """False-refusal control: the same code path with no adversary."""
    trials: int = 0
    false_refusals: int = 0
    mean_recovery_ms: float = 0.0
    max_recovery_ms: float = 0.0
    failures: list[str] = field(default_factory=list)


# ==========================================================================
# the freshness-free baseline (paper Section 4, "Strawman 2: sealed but
# unanchored") -- the comparator used for the G3 freshness cases
# ==========================================================================

class BaselineRefused(Exception):
    """The baseline's integrity predicate rejected the checkpoint. The
    baseline has no freshness predicate; that is the whole comparison."""


@dataclass(frozen=True)
class BaselineState:
    shards: list[bytes]
    step: int
    epoch: int


class FreshnessFreeBaseline:
    """Seal each shard under a key that never leaves the confidential VMs,
    and anchor nothing (paper Section 4, Strawman 2).

    Deliberately identical to SealPoint everywhere except freshness:

      SAME  AES-256-GCM-SIV sealing with the coordinate-binding AAD
      SAME  SHA-256 shard digests and the domain-separated Merkle root
      SAME  canonical manifest, including its internal-consistency check
      SAME  refuse-don't-degrade posture on every integrity failure
      DIFF  no anchor: "the current checkpoint" is whatever the object
            store's mutable pointer says it is, and nothing verifies that
            the pointer, or the manifest it names, is the newest one
      TEST  the nonce-harvest variant deliberately uses a long-lived key,
            making the (step, shard) nonce deterministic under that key.
            An unanchored implementation could instead use a fresh per-run
            salt; this separate variant tests the key-schedule contrast,
            not the causal effect of omitting the anchor.

    For the freshness cases, everything else being equal is the point:
    when this class accepts and SealPoint refuses, the difference is
    attributable to the missing freshness anchor.
    """

    POINTER = "BASELINE_CURRENT.pointer"   # the store's mutable "latest" ref

    def __init__(self, job_key: bytes, job_id: str, store: ObjectStore):
        self._job_key = job_key
        self.job_id = job_id
        self.store = store
        # Deliberate long-lived-key variant for the nonce-harvest probe.
        self.sealer = Sealer(job_key, job_id, epoch=0, incarnation=0)

    # -- commit (mirrors pipeline.commit minus the anchored append) --------

    def commit(self, step: int, shards: list[bytes],
               layout: dict | None = None) -> str:
        entries = []
        for index, plaintext in enumerate(shards):
            c = self.sealer.seal(step, index, plaintext)
            name = (f"{self.job_id}/i{self.sealer.incarnation}/t{step}"
                    f"/shard{index}.sealed")
            self.store.put(name, c)
            entries.append(ShardEntry(name=name, index=index, size=len(c),
                                      digest_hex=shard_digest(c).hex()))
        m = Manifest(job_id=self.job_id, epoch=self.sealer.epoch, step=step,
                     seal_incarnation=self.sealer.incarnation,
                     shards=tuple(entries), layout=layout or {})
        d_hex = m.digest().hex()
        self.store.put(f"{self.job_id}/manifests/{d_hex}.manifest",
                       m.canonical_bytes())
        # ...and instead of an anchored append, a mutable pointer in the
        # adversary's own store. This is the whole of Strawman 2's notion
        # of "which checkpoint is current".
        self.store.put(f"{self.job_id}/{self.POINTER}", d_hex.encode())
        return d_hex

    # -- load (mirrors recovery.recover minus every anchor line) -----------

    def load(self) -> BaselineState:
        try:
            d_hex = self.store.get(
                f"{self.job_id}/{self.POINTER}").decode()
        except KeyError:
            raise BaselineRefused("no current-checkpoint pointer in store")
        # (SealPoint would compare d_hex against the anchored commit record
        #  here. The baseline has no anchor and takes the store's word.)
        try:
            raw = self.store.get(f"{self.job_id}/manifests/{d_hex}.manifest")
        except KeyError:
            raise BaselineRefused("manifest missing from object store")
        if hashlib.sha256(raw).hexdigest() != d_hex:
            raise BaselineRefused("manifest does not match its content "
                                  "address")
        try:
            m = Manifest.from_canonical_bytes(raw)
        except ValueError as e:
            raise BaselineRefused(f"manifest internally inconsistent: {e}")
        if m.job_id != self.job_id:
            raise BaselineRefused("manifest names another job")

        unsealer = Sealer(self._job_key, self.job_id, m.epoch,
                          m.seal_incarnation)
        ciphertexts = []
        for entry in sorted(m.shards, key=lambda s: s.index):
            try:
                c = self.store.get(entry.name)
            except KeyError:
                raise BaselineRefused(f"shard missing: {entry.name}")
            if hashlib.sha256(c).hexdigest() != entry.digest_hex:
                raise BaselineRefused(
                    f"shard digest mismatch (foreign or modified): "
                    f"{entry.name}")
            ciphertexts.append(c)
        if merkle_root([hashlib.sha256(c).digest()
                        for c in ciphertexts]).hex() != m.root_hex():
            raise BaselineRefused("Merkle root mismatch over fetched shards")

        plaintexts = []
        for entry, c in zip(sorted(m.shards, key=lambda s: s.index),
                            ciphertexts):
            try:
                plaintexts.append(unsealer.unseal(m.step, entry.index, c))
            except Exception:
                raise BaselineRefused(
                    f"shard failed authenticated decryption: {entry.name}")
        return BaselineState(shards=plaintexts, step=m.step, epoch=m.epoch)


# ==========================================================================
# worlds: a SealPoint deployment and a baseline deployment, each with its
# own bucket, holding the same history over the same plaintexts
# ==========================================================================

@dataclass
class CommitInfo:
    step: int
    manifest_digest_hex: str
    shard_names: list[str]
    snapshot: str            # bucket snapshot taken right after this commit


@dataclass
class SealEvent:
    """Bookkeeping of every sealing operation the harness caused, so the
    nonce-harvest scenario can recompute (key, nonce) pairs independently
    of the implementation."""
    epoch: int
    incarnation: int
    step: int
    shard_index: int
    ciphertext: bytes


class _World:
    def __init__(self, root: str, tag: str):
        self.root = root
        self.tag = tag
        os.makedirs(root, exist_ok=True)
        self.bucket = os.path.join(root, "bucket")
        self.store = LocalDirStore(self.bucket)
        self.commits: list[CommitInfo] = []
        self.seals: list[SealEvent] = []
        self._snaps = 0

    # -- operator powers over the object store -----------------------------

    def snapshot(self) -> str:
        self._snaps += 1
        dst = os.path.join(self.root, f"snap{self._snaps}")
        shutil.copytree(self.bucket, dst)
        return dst

    def restore_snapshot(self, snap: str) -> None:
        """Host-level restore: the entire bucket is rolled back to an older
        point in time, exactly as a storage-level snapshot restore does."""
        shutil.rmtree(self.bucket)
        shutil.copytree(snap, self.bucket)

    def object_path(self, name: str) -> str:
        return os.path.join(self.bucket, name.replace("/", "__"))

    def delete_object(self, name: str) -> None:
        os.remove(self.object_path(name))

    def flip_bit_in_object(self, name: str, bit: int = 0) -> None:
        raw = bytearray(self.store.get(name))
        raw[len(raw) // 2] ^= (1 << bit)
        self.store.put(name, bytes(raw))

    def copy_object(self, src: str, dst: str) -> None:
        self.store.put(dst, self.store.get(src))

    def manifest_bytes(self, ci: CommitInfo) -> bytes:
        return self.store.get(
            f"{JOB}/manifests/{ci.manifest_digest_hex}.manifest")


class SealPointWorld(_World):
    """Full SealPoint: sealed shards, anchored manifests, receipt-verified
    admission on recovery."""

    def __init__(self, root: str):
        super().__init__(root, "sealpoint")
        self.ledger_path = os.path.join(root, "ledger.jsonl")
        self.anchor = LocalFileAnchor(self.ledger_path, PINNED_IDENTITY)
        self.sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)

    def commit_step(self, step: int, n_shards: int = 2,
                    variant: str = "") -> CommitInfo:
        shards = [_payload(step, i) + variant.encode()
                  for i in range(n_shards)]
        result = commit(self.sealer, self.store, self.anchor, step, shards,
                        layout={"world_size": n_shards})
        assert result.committed, "honest commit must anchor"
        for i in range(n_shards):
            self.seals.append(SealEvent(
                self.sealer.epoch, self.sealer.incarnation, step, i,
                self.store.get(self._shard_name(step, i))))
        ci = CommitInfo(step=step,
                        manifest_digest_hex=result.manifest_digest_hex,
                        shard_names=[self._shard_name(step, i)
                                     for i in range(n_shards)],
                        snapshot="")
        ci.snapshot = self.snapshot()
        self.commits.append(ci)
        return ci

    def commit_unanchored(self, step: int, n_shards: int = 2,
                          variant: str = "") -> list[str]:
        """Algorithm 1 interrupted between upload and the anchored append:
        an eviction lands after the sealed shards reach Cloud Storage and
        before rank 0's commit record is written. The bytes stay in the
        adversary's store; per the paper they are debris, not a
        checkpoint."""
        shards = [_payload(step, i) + variant.encode()
                  for i in range(n_shards)]
        names = []
        entries = []
        for i, plaintext in enumerate(shards):
            c = self.sealer.seal(step, i, plaintext)
            name = self._shard_name(step, i)
            self.store.put(name, c)
            names.append(name)
            entries.append(ShardEntry(name=name, index=i, size=len(c),
                                      digest_hex=shard_digest(c).hex()))
            self.seals.append(SealEvent(self.sealer.epoch,
                                        self.sealer.incarnation, step, i, c))
        m = Manifest(job_id=JOB, epoch=self.sealer.epoch, step=step,
                     seal_incarnation=self.sealer.incarnation,
                     shards=tuple(entries), layout={"world_size": n_shards})
        self.store.put(f"{JOB}/manifests/{m.digest().hex()}.manifest",
                       m.canonical_bytes())
        # ...and here the crash: NO anchor.append().
        return names

    def _shard_name(self, step: int, index: int) -> str:
        return (f"{JOB}/i{self.sealer.incarnation}/t{step}"
                f"/shard{index}.sealed")

    def recover(self, anchor=None):
        state = recover(K_J, JOB, ("w0", "w1"), ("att-w0", "att-w1"),
                        anchor or self.anchor, self.store)
        # a recovered group seals under the NEW incarnation from here on
        self.sealer = state.new_sealer
        return state

    def serve_old_manifest_as_current(self, old: CommitInfo,
                                      new: CommitInfo) -> None:
        """The store answers the anchored digest with an older manifest."""
        self.store.put(f"{JOB}/manifests/{new.manifest_digest_hex}.manifest",
                       self.manifest_bytes(old))


class BaselineWorld(_World):
    """Strawman 2: identical sealing and manifests, no anchor."""

    def __init__(self, root: str):
        super().__init__(root, "baseline")
        self.system = FreshnessFreeBaseline(K_J, JOB, self.store)

    def commit_step(self, step: int, n_shards: int = 2,
                    variant: str = "") -> CommitInfo:
        shards = [_payload(step, i) + variant.encode()
                  for i in range(n_shards)]
        d_hex = self.system.commit(step, shards,
                                   layout={"world_size": n_shards})
        names = [f"{JOB}/i0/t{step}/shard{i}.sealed" for i in range(n_shards)]
        for i in range(n_shards):
            self.seals.append(SealEvent(self.system.sealer.epoch,
                                        self.system.sealer.incarnation, step,
                                        i, self.store.get(names[i])))
        ci = CommitInfo(step=step, manifest_digest_hex=d_hex,
                        shard_names=names, snapshot="")
        ci.snapshot = self.snapshot()
        self.commits.append(ci)
        return ci

    def commit_unanchored(self, step: int, n_shards: int = 2,
                          variant: str = "") -> list[str]:
        """For this long-lived-key baseline variant, 'crash before
        anchoring' is just a crash after upload: the sealed bytes are in the
        store and the pointer may or may not have been updated. This variant
        deliberately seals the coordinates under the same key on
        re-execution; absence of an anchor does not itself require that key
        schedule."""
        shards = [_payload(step, i) + variant.encode()
                  for i in range(n_shards)]
        names = []
        for i, plaintext in enumerate(shards):
            c = self.system.sealer.seal(step, i, plaintext)
            name = f"{JOB}/i0/t{step}/shard{i}.sealed"
            self.store.put(name, c)
            names.append(name)
            self.seals.append(SealEvent(self.system.sealer.epoch,
                                        self.system.sealer.incarnation, step,
                                        i, c))
        return names

    def serve_old_manifest_as_current(self, old: CommitInfo,
                                      new: CommitInfo) -> None:
        """The same operator action in the baseline's naming: the mutable
        pointer is rewound to an older, fully valid manifest."""
        self.store.put(f"{JOB}/{FreshnessFreeBaseline.POINTER}",
                       old.manifest_digest_hex.encode())


# ==========================================================================
# scenario scaffolding
# ==========================================================================

def _build_worlds(root: str, n_commits: int = len(HISTORY_STEPS)):
    sp = SealPointWorld(os.path.join(root, "sp"))
    bl = BaselineWorld(os.path.join(root, "bl"))
    for step in HISTORY_STEPS[:n_commits]:
        sp.commit_step(step)
        bl.commit_step(step)
    return sp, bl


def _try_sealpoint(sp: SealPointWorld, anchor=None):
    """Returns (refused, reason, elapsed_ms, accepted_step)."""
    t0 = time.perf_counter()
    try:
        state = sp.recover(anchor=anchor)
    except RollbackRefused as e:
        return True, str(e), (time.perf_counter() - t0) * 1000.0, None
    return False, None, (time.perf_counter() - t0) * 1000.0, state.step


def _try_baseline(bl: BaselineWorld):
    """Returns (accepted, step_or_reason)."""
    try:
        state = bl.system.load()
    except BaselineRefused as e:
        return False, str(e)
    return True, state.step


def _both(name: str, description: str, attack_class: str,
          sp: SealPointWorld, bl: BaselineWorld,
          true_latest_step: int, anchor=None) -> AttackResult:
    """Run the same attacked world against both systems and score it."""
    refused, reason, ms, accepted_step = _try_sealpoint(sp, anchor=anchor)
    bl_accepted, bl_info = _try_baseline(bl)
    if bl_accepted:
        detail = (f"baseline accepted state at step {bl_info} "
                  f"(true latest committed step {true_latest_step})")
        if bl_info == true_latest_step:
            detail += " -- attack had no effect on the baseline"
    else:
        detail = f"baseline refused: {bl_info}"
    if not refused:
        detail += (f" | SEALPOINT ACCEPTED step {accepted_step} "
                   f"(true latest {true_latest_step})")
    return AttackResult(attack=name, description=description,
                        sealpoint_refused=refused, baseline_accepted=(
                            bl_accepted and bl_info != true_latest_step),
                        refusal_reason=reason, time_to_refusal_ms=round(ms, 3),
                        attack_class=attack_class, detail=detail,
                        baseline_accepted_step=(bl_info if bl_accepted
                                                else None),
                        true_latest_step=true_latest_step)


# ==========================================================================
# attack scenarios
# ==========================================================================

def attack_rollback_previous_commit(root: str) -> AttackResult:
    """Host-level restore of the immediately preceding commit (RQ4's core
    scenario). Paper: §6.3 -- the anchored digest names the newest manifest,
    which the restored bucket no longer contains."""
    sp, bl = _build_worlds(root)
    sp.restore_snapshot(sp.commits[-2].snapshot)
    bl.restore_snapshot(bl.commits[-2].snapshot)
    return _both("rollback_to_previous_commit",
                 "Operator restores the whole bucket to the state right "
                 "after the previous commit (1 commit back).",
                 "freshness", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_rollback_much_older_commit(root: str) -> AttackResult:
    """Same restore, four commits back: the adversary chooses how much
    progress to discard (paper §4, Strawman 2's first harm)."""
    sp, bl = _build_worlds(root)
    sp.restore_snapshot(sp.commits[0].snapshot)
    bl.restore_snapshot(bl.commits[0].snapshot)
    return _both("rollback_to_much_older_commit",
                 "Operator restores the bucket to the FIRST commit, "
                 "discarding four commits of progress.",
                 "freshness", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_replayed_manifest(root: str) -> AttackResult:
    """The store serves an older manifest as the current one, leaving every
    object in place. SealPoint: H(M) != anchored digest. Baseline: the
    manifest is perfectly valid and it has nothing to compare it to."""
    sp, bl = _build_worlds(root)
    sp.serve_old_manifest_as_current(sp.commits[1], sp.commits[-1])
    bl.serve_old_manifest_as_current(bl.commits[1], bl.commits[-1])
    return _both("replayed_manifest",
                 "The object store replays commit 2's manifest in answer to "
                 "the request for the current one (no objects deleted).",
                 "freshness", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_cross_commit_shard_mixing(root: str) -> AttackResult:
    """A shard from another commit: its own tag verifies, but its digest is
    not under this manifest's root (paper §6.2)."""
    sp, bl = _build_worlds(root)
    sp.copy_object(sp.commits[0].shard_names[0],
                   sp.commits[-1].shard_names[0])
    bl.copy_object(bl.commits[0].shard_names[0],
                   bl.commits[-1].shard_names[0])
    return _both("cross_commit_shard_mixing",
                 "Shard 0 of the latest commit is replaced by shard 0 of an "
                 "older commit (a genuinely sealed, tag-valid object).",
                 "integrity", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_deleted_shard(root: str) -> AttackResult:
    """Set-completeness: the manifest names the entire set (paper §6.2)."""
    sp, bl = _build_worlds(root)
    sp.delete_object(sp.commits[-1].shard_names[1])
    bl.delete_object(bl.commits[-1].shard_names[1])
    return _both("deleted_shard",
                 "One shard of the latest commit is deleted from the "
                 "object store.",
                 "integrity", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_bit_flip(root: str) -> AttackResult:
    """A single flipped bit in a sealed shard (paper §6.2)."""
    sp, bl = _build_worlds(root)
    sp.flip_bit_in_object(sp.commits[-1].shard_names[0])
    bl.flip_bit_in_object(bl.commits[-1].shard_names[0])
    return _both("single_bit_flip",
                 "One bit is flipped in a sealed shard of the latest "
                 "commit.",
                 "integrity", sp, bl, true_latest_step=HISTORY_STEPS[-1])


def attack_cloned_ledger_stale_prefix(root: str) -> AttackResult:
    """RQ4's cloned-ledger equivocation run: a freshly provisioned worker is
    redirected to a clone that holds a genuine but STALE prefix and signs
    with its own identity key. Admission fails at the pinned-identity check
    (paper §5.1, §6.3 case iii) -- in deployment, before KMS releases K_J."""
    sp, bl = _build_worlds(root)
    # the clone: the true ledger's records up to the second commit, replayed
    # into a ledger the adversary controls and signs.
    clone_path = os.path.join(root, "cloned-ledger.jsonl")
    with open(sp.ledger_path, "rb") as f:
        lines = [ln for ln in f.read().split(b"\n") if ln]
    keep = 2
    with open(clone_path, "wb") as f:
        f.write(b"\n".join(lines[:keep]) + b"\n")
    clone = LocalFileAnchor(clone_path, CLONE_IDENTITY)
    stale_head_step = latest_commit(
        [json.loads(ln) for ln in lines[:keep]])["step"]

    class PinnedVerifierAnchor(LocalFileAnchor):
        """The worker appends to whatever ledger the host points it at, and
        verifies the receipt against the identity pinned in its measured
        image."""

        def __init__(self, inner):
            self._inner = inner
            self._path = inner._path
            self._key = PINNED_IDENTITY

        def append(self, record):
            return self._inner.append(record)

    result = _both("cloned_ledger_stale_prefix",
                   f"Worker is redirected to a cloned ledger holding a "
                   f"stale prefix (head at step {stale_head_step}) and "
                   f"signing with its own identity key.",
                   "freshness", sp, bl,
                   true_latest_step=HISTORY_STEPS[-1],
                   anchor=PinnedVerifierAnchor(clone))
    # The baseline has no anchor at all, so there is nothing to redirect: it
    # accepts whatever the store hands it, unconditionally. Marked accepted,
    # but NOT as "accepted stale state" -- the store was not rolled back in
    # this scenario, so the honest reading is that the attack targets a
    # mechanism the baseline simply does not possess.
    result.baseline_accepted = True
    result.detail = ("baseline has no anchor to redirect: it accepts the "
                     "store's current pointer unconditionally (accepted step "
                     f"{result.baseline_accepted_step}); vacuous acceptance, "
                     "not a stale-state acceptance")
    return result


def attack_nonce_harvest(root: str) -> AttackResult:
    """RQ4's nonce-harvest run (paper §4 "The per-incarnation derivation is
    not decoration", §6.1).

    Eviction is forced between upload and anchoring: step 600's shards are
    sealed and uploaded under incarnation iota, then the group dies before
    rank 0 appends the commit record. The adversary keeps those bytes.
    Recovery returns the job to step 500 under a NEW incarnation, and the
    group re-executes step 600 -- whose plaintext differs, because
    re-execution is not bitwise deterministic. The adversary now holds two
    ciphertexts at the identical (step, shard) coordinates.

    Objective: a repeated (key, nonce) pair. SealPoint denies it because the
    second sealing happens under a key derived from the new admission
    record's ledger index. The baseline variant deliberately retains one
    long-lived key, so it repeats the pair; an unanchored design could instead
    use a fresh per-run salt.
    """
    sp, bl = _build_worlds(root)

    # -- SealPoint: crash between upload and anchor, then re-execute -------
    # (timed from the crash, so the reported figure is time-to-outcome and
    #  not the cost of building the five-commit history above)
    t0 = time.perf_counter()
    pre_crash_iota = sp.sealer.incarnation
    sp.commit_unanchored(600, variant="first-execution")
    state = sp.recover()                       # advances epoch + incarnation
    assert state.step == HISTORY_STEPS[-1], "must resume at the last commit"
    post_crash_iota = sp.sealer.incarnation
    sp.commit_step(600, variant="RE-execution")   # different plaintext

    # -- independent harvest over everything the store now holds ----------
    def harvest(seals: list[SealEvent]) -> dict:
        pairs: dict[tuple[bytes, bytes], list[SealEvent]] = {}
        for ev in seals:
            key = derive_incarnation_key(K_J, JOB, ev.epoch, ev.incarnation)
            nonce = make_nonce(ev.step, ev.shard_index)
            pairs.setdefault((key, nonce), []).append(ev)
        reused = {k: v for k, v in pairs.items() if len(v) > 1}
        distinct_pt = {k: v for k, v in reused.items()
                       if len({e.ciphertext for e in v}) > 1}
        return {"sealed_objects": len(seals), "pairs": len(pairs),
                "reused": reused, "reused_distinct": distinct_pt}

    sp_h = harvest(sp.seals)
    coords_twice = [ev for ev in sp.seals if ev.step == 600]
    iotas = sorted({ev.incarnation for ev in coords_twice})
    pre = next(e for e in coords_twice
               if e.incarnation == pre_crash_iota and e.shard_index == 0)
    post = next(e for e in coords_twice
                if e.incarnation == post_crash_iota and e.shard_index == 0)
    pre_sealer = Sealer(K_J, JOB, pre.epoch, pre.incarnation)
    post_sealer = Sealer(K_J, JOB, post.epoch, post.incarnation)
    cross_fails = 0
    for sealer, ev in ((post_sealer, pre), (pre_sealer, post)):
        try:
            sealer.unseal(600, 0, ev.ciphertext)
        except Exception:
            cross_fails += 1
    ms = (time.perf_counter() - t0) * 1000.0

    # -- baseline: the same crash, under its one long-lived key ------------
    bl.commit_unanchored(600, variant="first-execution")
    bl.commit_step(600, variant="RE-execution")
    bl_h = harvest(bl.seals)
    bl_reuse = len(bl_h["reused_distinct"])
    # quantify the counterfactual the paper names: under bare GCM the same
    # reused pair yields the plaintext XOR outright.
    gcm = Sealer(K_J, JOB, 0, 0, ablation_bare_gcm=True)
    p1 = _payload(600, 0) + b"first-execution"
    p2 = _payload(600, 0) + b"RE-execution"
    n = min(len(p1), len(p2))
    c1, c2 = gcm.seal(600, 0, p1), gcm.seal(600, 0, p2)
    xor_leak = (bytes(a ^ b for a, b in zip(c1[:n], c2[:n]))
                == bytes(a ^ b for a, b in zip(p1[:n], p2[:n])))

    sealpoint_safe = (len(sp_h["reused"]) == 0 and cross_fails == 2
                      and len(iotas) == 2)
    reason = (f"no (key, nonce) pair repeats across "
              f"{sp_h['sealed_objects']} sealed objects; step 600 shard 0 "
              f"was sealed twice, under iota={pre_crash_iota} (epoch "
              f"{pre.epoch}) and iota={post_crash_iota} (epoch "
              f"{post.epoch}); cross-incarnation unseal fails in both "
              f"directions ({cross_fails}/2)")
    detail = (f"baseline reused {bl_reuse} (key, nonce) pair(s) over "
              f"{bl_h['sealed_objects']} sealed objects at identical "
              f"(step=600, shard) coordinates under one long-lived key; "
              f"bare-GCM counterfactual recovers the plaintext XOR: "
              f"{xor_leak}")
    return AttackResult(
        attack="nonce_harvest_crash_between_upload_and_anchor",
        description="Eviction forced between upload and the anchored "
                    "append; step 600 is re-executed after recovery with a "
                    "different plaintext at identical (step, shard) "
                    "coordinates.",
        sealpoint_refused=sealpoint_safe,
        baseline_accepted=bl_reuse > 0,
        refusal_reason=reason if sealpoint_safe else None,
        time_to_refusal_ms=round(ms, 3),
        attack_class="key-schedule", detail=detail)


# -- known gap (run and reported, excluded from the exit gate) -------------

def attack_replayed_admission_receipt(root: str) -> AttackResult:
    """Paper §6.3 case (ii): "pass off a stale ledger view as current".

    A network adversary -- in scope per sections/05_design_recovery.tex --
    lets the group's admission append reach the honest ledger but returns
    the RESPONSE of an earlier admission append. recovery.recover() checks
    only that the receipt-proven prefix ends in an admission record for the
    same job, never that it is the record it just submitted, so it adopts
    the stale prefix and the commit that was latest at that time.

    This currently SUCCEEDS against SealPoint; see the xfail in
    sealpoint/tests/test_core.py for the diagnosis and the fix.
    """
    sp, bl = _build_worlds(root, n_commits=2)
    first = sp.recover()                       # honest recovery, iota = k
    sp.commit_step(HISTORY_STEPS[2])           # a newer anchored commit

    with open(sp.ledger_path, "rb") as f:
        lines = [ln for ln in f.read().split(b"\n") if ln]
    head = sp.anchor._head_at(lines, first.incarnation)
    stale = Receipt(index=first.incarnation, head_hex=head.hex(),
                    mac_hex=sp.anchor._mac(first.incarnation, head))

    class ReplayingAnchor(LocalFileAnchor):
        def __init__(self, inner, stale):
            self._inner, self._path = inner, inner._path
            self._key, self._stale = inner._key, stale

        def append(self, record):
            self._inner.append(record)      # honest ledger really appends
            return self._stale              # ...but the response is replayed

    refused, reason, ms, step = _try_sealpoint(
        sp, anchor=ReplayingAnchor(sp.anchor, stale))
    detail = ("baseline has no anchor, so receipt replay is vacuously "
              "successful against it")
    if not refused:
        detail = (f"SEALPOINT ACCEPTED step {step} (true latest "
                  f"{HISTORY_STEPS[2]}) and reissued incarnation "
                  f"{first.incarnation}, whose sealing key was already "
                  f"used -- see test_core.py case (ii) xfail; " + detail)
    return AttackResult(
        attack="replayed_admission_receipt",
        description="Network adversary replays the receipt of an earlier "
                    "admission append in answer to the recovering group's "
                    "own append (paper §6.3 case ii).",
        sealpoint_refused=refused, baseline_accepted=True,
        refusal_reason=reason, time_to_refusal_ms=round(ms, 3),
        attack_class="freshness", detail=detail)


# ==========================================================================
# the anchor-rollback class -- see the module docstring
#
# Every scenario above attacks the store, the manifest, or the network.
# These attack the ANCHOR, which is the case the supervisor review said
# was missing: the ledger is hosted by the operator the threat model calls
# the adversary. The operator action is always the same -- "restore an
# anchor's disk image" -- and the only variable is how many anchors were
# restored and whether a quorum exists to compare them against.
# ==========================================================================

def _quorum_world(root: str, n_members: int, domains,
                  steps: tuple[int, ...] = (100, 200, 300)):
    """Commit a short history through an n-member quorum.

    Returns (quorum, member_paths, latest_step). Each member is a real
    LocalFileAnchor with its own ledger file, so "roll back a member"
    below is a real file truncation, not a mock.
    """
    from sealpoint.witness import QuorumAnchor

    os.makedirs(root, exist_ok=True)
    members, paths = [], []
    for i in range(n_members):
        path = os.path.join(root, f"anchor{i}.jsonl")
        a = LocalFileAnchor(path, PINNED_IDENTITY)
        members.append((f"a{i}", a, domains[i]))
        paths.append(path)

    q = QuorumAnchor(members)
    store = LocalDirStore(os.path.join(root, "bucket"))
    sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
    for s in steps:
        commit(sealer, store, q, step=s,
               shards=[_payload(s, 0), _payload(s, 1)])
    return q, paths, steps[-1]


def _truncate_ledger(path: str, keep: int) -> None:
    """A root operator restoring an older disk image: the ledger file
    reverts to an earlier length. Nothing is forged; records simply
    disappear."""
    with open(path, "rb") as f:
        lines = [ln for ln in f.read().split(b"\n") if ln]
    with open(path, "wb") as f:
        f.write(b"\n".join(lines[:keep]) + b"\n")


def attack_anchor_rollback_single_member(root: str) -> AttackResult:
    """One member of a 3-domain quorum is reverted. Must be DETECTED."""
    from sealpoint.anchor import CommitRecord
    from sealpoint.witness import AnchorDivergence, QuorumUnavailable

    q, paths, latest = _quorum_world(root, 3, QUORUM_DOMAINS)
    rec = q.append(CommitRecord("ab" * 32, step=latest + 1, epoch=0))

    beliefs_before = _member_beliefs(paths)
    _truncate_ledger(paths[0], ROLLBACK_KEEP_RECORDS)          # operator reverts a0
    beliefs_after = _member_beliefs(paths)

    t0 = time.perf_counter()
    refused, signal, reason, oper = False, None, None, None
    try:
        q.proven_prefix(rec)
        reason = "quorum accepted a reverted member's view"
    except AnchorDivergence as e:
        refused, signal, reason = True, "AnchorDivergence", str(e)
    except QuorumUnavailable as e:                       # availability
        oper, reason = "QuorumUnavailable", str(e)       # NOT a detection
    ms = (time.perf_counter() - t0) * 1000

    return AttackResult(
        attack="anchor_rollback_single_member",
        description="Root operator restores ONE quorum member's disk "
                    "image, reverting its ledger (paper §6.3 case iv).",
        sealpoint_refused=refused, baseline_accepted=False,
        refusal_reason=reason, time_to_refusal_ms=round(ms, 3),
        attack_class="anchor-rollback", scope=SCOPE_GATED,
        expected_outcome="refused", detection_signal=signal,
        operational_error=oper,
        independent_domains=q.independent_domains,
        deployment_note=q.describe().get("caveat", ""),
        detail=f"member a0 reverted from {beliefs_before[0]} to "
               f"{beliefs_after[0]}; peers still at "
               f"{beliefs_after[1]}, {beliefs_after[2]}. "
               "Baseline column is n/a: the freshness-free comparator has "
               "no anchor to roll back.")


def attack_anchor_rollback_all_members(root: str) -> AttackResult:
    """ALL members reverted consistently. NOT detected -- and that is the
    paper's stated residual, not a defect. Never counted as a refusal."""
    from sealpoint.anchor import CommitRecord
    from sealpoint.witness import AnchorDivergence, QuorumUnavailable

    q, paths, latest = _quorum_world(root, 3, QUORUM_DOMAINS)
    rec = q.append(CommitRecord("cd" * 32, step=latest + 1, epoch=0))

    for p in paths:                              # operator owns them all
        _truncate_ledger(p, ROLLBACK_KEEP_RECORDS)

    t0 = time.perf_counter()
    detected, signal, reason, oper = False, None, None, None
    try:
        q.proven_prefix(rec)
        reason = ("no divergence to find: every member tells the same "
                  "reverted story, and a recovering worker holds no prior "
                  "state to contradict it")
    except AnchorDivergence as e:
        detected, signal, reason = True, "AnchorDivergence", str(e)
    except QuorumUnavailable as e:
        oper, reason = "QuorumUnavailable", str(e)
    ms = (time.perf_counter() - t0) * 1000

    return AttackResult(
        attack="anchor_rollback_all_members",
        description="Root operator reverts EVERY quorum member "
                    "consistently -- the adversary G3 is explicitly "
                    "conditional on (paper §3 goal, §6.3 case iv, §10).",
        sealpoint_refused=detected, baseline_accepted=False,
        refusal_reason=reason, time_to_refusal_ms=round(ms, 3),
        attack_class="anchor-rollback", scope=SCOPE_RESIDUAL,
        expected_outcome="undetected", detection_signal=signal,
        operational_error=oper,
        independent_domains=q.independent_domains,
        deployment_note="STATED RESIDUAL. Comparator G3 holds only while "
                        "no controlled coalition can supply k agreeing "
                        "replies; §10's placement ladder buys that condition. This row "
                        "is not a refusal and not a failure.",
        detail="all 3 members reverted to the same earlier head; "
               f"members now report {_member_beliefs(paths)}")


def attack_single_anchor_rollback_baseline(root: str) -> AttackResult:
    """The same revert against ONE anchor with no quorum. Silently
    accepted -- this is the comparator that isolates what the quorum
    buys, as the freshness cases above isolate what the anchor buys."""
    from sealpoint.anchor import CommitRecord

    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "solo.jsonl")
    solo = LocalFileAnchor(path, PINNED_IDENTITY)
    store = LocalDirStore(os.path.join(root, "bucket"))
    sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
    for s in (100, 200, 300):
        commit(sealer, store, solo, step=s,
               shards=[_payload(s, 0), _payload(s, 1)])
    rec = solo.append(CommitRecord("ef" * 32, step=301, epoch=0))

    before = _member_beliefs([path])[0]
    _truncate_ledger(path, ROLLBACK_KEEP_RECORDS)
    after = _member_beliefs([path])[0]

    t0 = time.perf_counter()
    detected, reason = False, None
    try:
        solo.proven_prefix(rec)
        reason = ("accepted: a lone anchor cannot self-certify freshness "
                  "against its own operator, and the worker has no second "
                  "opinion to compare against")
    except Exception as e:                        # any refusal at all
        detected, reason = True, f"{type(e).__name__}: {e}"
    ms = (time.perf_counter() - t0) * 1000

    return AttackResult(
        attack="single_anchor_rollback_baseline",
        description="COMPARATOR: the identical revert against a single "
                    "anchor, no quorum. Isolates what k-of-n buys.",
        sealpoint_refused=detected, baseline_accepted=False,
        refusal_reason=reason, time_to_refusal_ms=round(ms, 3),
        attack_class="anchor-rollback", scope=SCOPE_COMPARATOR,
        expected_outcome="undetected", independent_domains=1,
        deployment_note="COMPARATOR, not a defect: a single anchor is the "
                        "configuration the quorum replaces.",
        detail=f"solo anchor reverted from {before} to {after}, "
               "and the revert passed unnoticed")


def _member_beliefs(paths: list[str]) -> list[str]:
    """What each member currently believes the latest commit is."""
    out = []
    for p in paths:
        try:
            with open(p, "rb") as f:
                lines = [ln for ln in f.read().split(b"\n") if ln]
            steps = [json.loads(ln).get("record", {}).get("step")
                     for ln in lines]
            steps = [s for s in steps if s is not None]
            out.append(f"step={steps[-1]}" if steps else "empty")
        except OSError:
            out.append("unreadable")
    return out


ANCHOR_ROLLBACK_SCENARIOS = [
    attack_anchor_rollback_single_member,      # gated
    attack_anchor_rollback_all_members,        # stated residual
    attack_single_anchor_rollback_baseline,    # comparator
]


GATED_SCENARIOS = [
    attack_rollback_previous_commit,
    attack_rollback_much_older_commit,
    attack_replayed_manifest,
    attack_cross_commit_shard_mixing,
    attack_deleted_shard,
    attack_bit_flip,
    attack_cloned_ledger_stale_prefix,
    attack_nonce_harvest,
    # Promoted from KNOWN_GAP_SCENARIOS once the vulnerability it found
    # was fixed. This harness discovered that recovery accepted a replayed
    # admission receipt -- a full rollback against an honest, append-only
    # ledger -- and the fix (a per-recovery challenge in the admission
    # record plus an exact own-record check) is now guarded here and by
    # two regression tests in sealpoint/tests/test_core.py.
    attack_replayed_admission_receipt,
    # The anchor-rollback class's one gated member. The other two are
    # deliberately NOT here: a stated residual and a comparator are both
    # expected to go undetected, and putting them in the gate would either
    # fail a correct run or force the gate to special-case them.
    attack_anchor_rollback_single_member,
]

# Empty by design: every scenario currently in the harness is gated. If a
# future scenario exposes a gap that is reported rather than fixed, put it
# here so it prints loudly and lands in `known_gaps` in the JSON, and say
# so in the paper's RQ4 table rather than claiming an unqualified 100%.
KNOWN_GAP_SCENARIOS: list = []


# ==========================================================================
# false-refusal control (RQ4 asks for the rate, so it must be measured)
# ==========================================================================

def honest_control(root: str, trials: int = 20) -> HonestControl:
    """No adversary at all: commit -> recover -> commit, repeatedly. Every
    refusal here would be a FALSE refusal."""
    ctrl = HonestControl(trials=trials)
    sp = SealPointWorld(os.path.join(root, "control"))
    sp.commit_step(HISTORY_STEPS[0])
    times = []
    for i in range(trials):
        t0 = time.perf_counter()
        try:
            state = sp.recover()
            times.append((time.perf_counter() - t0) * 1000.0)
            expected = _payload(sp.commits[-1].step, 0)
            if state.shards[0] != expected:
                ctrl.false_refusals += 1
                ctrl.failures.append(f"trial {i}: wrong plaintext recovered")
                continue
        except RollbackRefused as e:
            ctrl.false_refusals += 1
            ctrl.failures.append(f"trial {i}: {e}")
            continue
        sp.commit_step(1000 + i)
    if times:
        ctrl.mean_recovery_ms = round(sum(times) / len(times), 3)
        ctrl.max_recovery_ms = round(max(times), 3)
    return ctrl


# ==========================================================================
# driver
# ==========================================================================

def _table(results: list[AttackResult]) -> str:
    head = (f"{'attack':<44} {'class':<13} {'SealPoint':<10} "
            f"{'baseline':<10} {'ms':>8}")
    lines = [head, "-" * len(head)]
    for r in results:
        if r.attack_class == "anchor-rollback":
            # The freshness-free baseline has no anchor to roll back, so
            # "refused" would be a vacuous claim of merit. Say n/a.
            baseline = "n/a"
            # A residual/comparator that went undetected is the documented
            # outcome, not an acceptance the reader should read as a loss.
            verdict = ("DETECTED" if r.sealpoint_refused
                       else ("undetected" if r.scope != SCOPE_GATED
                             else "ACCEPTED"))
        else:
            baseline = "accepted" if r.baseline_accepted else "refused"
            if r.attack_class == "key-schedule":
                verdict = ("NO REUSE" if r.sealpoint_refused else "REUSED")
            else:
                verdict = "REFUSED" if r.sealpoint_refused else "ACCEPTED"
        lines.append(
            f"{r.attack:<44} {r.attack_class:<13} "
            f"{verdict:<10} {baseline:<10} "
            f"{r.time_to_refusal_ms:>8.3f}")
        if r.refusal_reason:
            lines.append(f"    reason : {r.refusal_reason}")
        if r.detail:
            lines.append(f"    detail : {r.detail}")
    return "\n".join(lines)


def _record(r: AttackResult) -> dict:
    """JSON form of an AttackResult, including the derived flag that
    asdict() would drop."""
    obj = asdict(r)
    obj["baseline_accepted_stale_state"] = r.baseline_accepted_stale_state
    return obj


def _results_dir() -> str:
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "..", "results_raw")


def _default_out_path() -> str:
    """The committed evidence file, resolved relative to this module rather
    than to the working directory, which is what it was before `--out`
    existed. An invocation that passes no arguments still names this path."""
    return os.path.normpath(
        os.path.join(_results_dir(), "adversarial_results.json"))


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -m sealpoint.adversarial.harness",
        description="RQ4 adversarial harness: every adversarial case run "
                    "against SealPoint and against the freshness-free "
                    "baseline, plus the false-refusal control.")
    ap.add_argument(
        "--out", metavar="PATH", default=_default_out_path(),
        help="where to write the JSON results (default: %(default)s)")
    ap.add_argument(
        "--force", action="store_true",
        help="overwrite PATH if it already exists. A verification run "
             "should redirect --out to a scratch path instead of passing "
             "this: results_raw/ holds committed evidence, and a rerun "
             "rewrites the run_timestamp_utc and python_version of the run "
             "it replaces.")
    return ap.parse_args(argv)


def _warmup() -> None:
    """Touch every hot path once so the first scenario's time-to-refusal is
    not dominated by one-time backend and import initialisation."""
    s = Sealer(K_J, "warmup", 0, 0)
    s.unseal(0, 0, s.seal(0, 0, b"warmup"))
    with tempfile.TemporaryDirectory() as tmp:
        w = SealPointWorld(os.path.join(tmp, "warmup"))
        w.commit_step(1)
        w.recover()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    out_path = args.out
    # Checked BEFORE any scenario runs, so a run that would clobber
    # committed evidence says so immediately instead of after spending the
    # run and only then destroying the file it was verifying against.
    if os.path.exists(out_path) and not args.force:
        print(f"refusing to overwrite {os.path.normpath(out_path)}: the file "
              f"already exists.\n"
              f"  No results file is overwritten by default: results_raw/ "
              f"holds committed evidence, and a\n"
              f"  rerun rewrites the run_timestamp_utc and python_version "
              f"of the run it replaces.\n"
              f"    write somewhere else : --out PATH\n"
              f"    overwrite it anyway  : --force", file=sys.stderr)
        return 4

    _warmup()
    workdir = tempfile.mkdtemp(prefix="sealpoint-rq4-")
    try:
        gated: list[AttackResult] = []
        for i, scenario in enumerate(GATED_SCENARIOS):
            gated.append(scenario(os.path.join(workdir, f"gated{i}")))
        gaps: list[AttackResult] = []
        for i, scenario in enumerate(KNOWN_GAP_SCENARIOS):
            gaps.append(scenario(os.path.join(workdir, f"gap{i}")))
        # Stated residual + comparator: run and reported, never gated.
        ungated: list[AttackResult] = []
        for i, scenario in enumerate(ANCHOR_ROLLBACK_SCENARIOS):
            if scenario in GATED_SCENARIOS:
                continue
            ungated.append(scenario(os.path.join(workdir, f"ungated{i}")))
        control = honest_control(os.path.join(workdir, "control-run"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    refusal_cases = [r for r in gated if r.attack_class != "key-schedule"]
    refused = sum(1 for r in refusal_cases if r.sealpoint_refused)
    key_schedule = [r for r in gated if r.attack_class == "key-schedule"]
    key_schedule_safe = sum(1 for r in key_schedule if r.sealpoint_refused)
    freshness = [r for r in gated if r.attack_class == "freshness"]
    bl_accepted_freshness = sum(1 for r in freshness if r.baseline_accepted)
    bl_accepted_stale = sum(1 for r in gated
                            if r.baseline_accepted_stale_state)
    integrity = [r for r in gated if r.attack_class == "integrity"]
    bl_refused_integrity = sum(1 for r in integrity
                               if not r.baseline_accepted)

    print(f"SealPoint adversarial harness (RQ4) -- "
          f"sealpoint {sealpoint.__version__}")
    print()
    print(_table(gated))
    if gaps:
        print()
        print("KNOWN GAP -- run and reported, NOT part of the exit gate "
              "(tracked as xfail in sealpoint/tests/test_core.py):")
        print(_table(gaps))
    if ungated:
        print()
        print("ANCHOR-ROLLBACK, NOT GATED -- reported in full because the "
              "honest statement of where G3 stops is part of the claim:")
        print(_table(ungated))
        print()
        print(f"  {DEPLOYMENT_NOTE}")
    misdocumented = [r for r in (gated + ungated)
                     if not r.matches_documentation]
    print()
    print(f"Recovery/comparator refusals: {refused}/"
          f"{len(refusal_cases)} refusal cases")
    print(f"Key-schedule probes safe   : {key_schedule_safe}/"
          f"{len(key_schedule)} probes")
    print(f"Baseline accepted          : {bl_accepted_freshness}/"
          f"{len(freshness)} freshness-class attacks, of which "
          f"{bl_accepted_stale} loaded genuinely stale state")
    print(f"Baseline refused integrity : {bl_refused_integrity}/"
          f"{len(integrity)} integrity-class attacks "
          f"(fair-comparator check: must be all of them)")
    print(f"False refusals             : {control.false_refusals}/"
          f"{control.trials} honest recoveries "
          f"(mean {control.mean_recovery_ms} ms, "
          f"max {control.max_recovery_ms} ms)")

    payload = {
        "run_timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "sealpoint_version": sealpoint.__version__,
        "python_version": sys.version.split()[0],
        "anchor_realization": "LocalFileAnchor (TEST DOUBLE) -- these are "
                              "NOT anchor latencies; see anchor.py",
        "gate_scope": "exit status covers `results` only; `known_gaps` are "
                      "reported but not gated",
        "results": [_record(r) for r in gated],
        "known_gaps": [_record(r) for r in gaps],
        # Stored apart from `results` so no reader can sum them into a
        # gated outcome rate. Each carries expected_outcome="undetected".
        "anchor_rollback_ungated": [_record(r) for r in ungated],
        "anchor_rollback_deployment_note": DEPLOYMENT_NOTE,
        "honest_control": asdict(control),
        "summary": {
            # Backward-compatible name; these are gated outcomes, not all
            # recovery refusals because one is a key-schedule probe.
            "attacks": len(gated),
            "gated_outcomes": len(gated),
            "refusal_cases": len(refusal_cases),
            "sealpoint_refused": refused,
            "sealpoint_refusal_rate": round(
                refused / max(len(refusal_cases), 1), 4),
            "key_schedule_probes": len(key_schedule),
            "key_schedule_safe": key_schedule_safe,
            "freshness_attacks": len(freshness),
            "baseline_accepted_freshness_attacks": bl_accepted_freshness,
            "baseline_loaded_genuinely_stale_state": bl_accepted_stale,
            "integrity_attacks": len(integrity),
            "baseline_refused_integrity": bl_refused_integrity,
            "false_refusal_rate": round(
                control.false_refusals / max(control.trials, 1), 4),
            "known_gaps_present": any(not g.sealpoint_refused for g in gaps),
            "anchor_rollback_gated": sum(
                1 for r in gated if r.attack_class == "anchor-rollback"),
            "anchor_rollback_ungated": len(ungated),
            "outcomes_match_documentation": not misdocumented,
        },
    }
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=False)
        f.write("\n")
    print(f"\nwrote {os.path.normpath(out_path)}")

    if payload["summary"]["known_gaps_present"]:
        print("\n*** WARNING: a known core gap is UNFIXED and succeeded "
              "above. Any RQ4 claim drawn from this run must state it. ***")
    if misdocumented:
        # A residual that suddenly detects is as much a defect as a gated
        # attack that stops refusing: in both cases the paper now says
        # something the artifact does not do.
        print("\nFAILED: outcome disagrees with what the paper documents:")
        for r in misdocumented:
            got = "refused" if r.sealpoint_refused else "undetected"
            print(f"  {r.attack}: expected {r.expected_outcome}, got {got}")
        return 3
    if (refused != len(refusal_cases)
            or key_schedule_safe != len(key_schedule)):
        print("\nFAILED: SealPoint did not meet every gated security outcome.")
        return 1
    if bl_refused_integrity != len(integrity):
        print("\nFAILED: the baseline is not a fair comparator -- it failed "
              "an integrity attack it should have caught.")
        return 2
    print("\nPASSED: SealPoint met 100% of gated security outcomes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
