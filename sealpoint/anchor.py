"""Append-only freshness anchor (paper Section 5).

The anchor orders two record types:
  CommitRecord    (H(M), step, epoch)      -- Algorithm 1's append line;
                                             the atomic commit point.
  AdmissionRecord (job_id, membership,
                   attestation digests)    -- Algorithm 2's first append;
                                             its ledger index becomes the
                                             new incarnation number iota.

Every append returns a Receipt that the caller verifies against the pinned
service identity before trusting anything it implies. Recovery NEVER
performs a bare head read (paper Section 5: a bare read is replayable by
the network adversary); the receipt of the group's own admission append is
what proves the true head.

Deployment realizations are CCF or the Nimble endorser on three n2d
SEV-SNP CVMs (see the paper and docs/notes.md for the bring-up risk).
``LocalFileAnchor`` below is a TEST DOUBLE: it reproduces the interface
and the append-only/receipt semantics so the protocol logic and the
adversarial harness can run on a laptop. Its HMAC "service identity" key
stands in for the ledger identity pinned in the measured worker image; it
is NOT the security mechanism the paper claims, and nothing in the
evaluation may present LocalFileAnchor latencies as anchor latencies.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class CommitRecord:
    manifest_digest_hex: str
    step: int
    epoch: int

    def to_obj(self) -> dict:
        return {"type": "commit", "manifest_digest": self.manifest_digest_hex,
                "step": self.step, "epoch": self.epoch}


@dataclass(frozen=True)
class AdmissionRecord:
    job_id: str
    membership: tuple[str, ...]           # worker identities
    attestation_digests: tuple[str, ...]  # hex digests of evidence
    epoch: int                            # the NEW epoch this admission opens
    challenge: str                        # per-recovery freshness nonce, hex

    # `challenge` is what makes the admission append UNREPLAYABLE, and it
    # is load-bearing rather than decorative. Without it, two recoveries
    # of the same membership produce byte-identical records, so a network
    # adversary could hand a recovering group the receipt of an EARLIER
    # admission: that receipt genuinely verifies, its proven prefix ends
    # in an admission record for the right job, and the group would then
    # recover to whatever commit was latest back then -- a full rollback
    # against an honest, append-only ledger. The group therefore draws a
    # fresh random challenge, and requires the receipt-proven prefix to
    # end in EXACTLY the record it submitted (recovery.py). Only the true
    # append of that record can produce such a prefix.

    def to_obj(self) -> dict:
        return {"type": "admission", "job_id": self.job_id,
                "membership": list(self.membership),
                "attestation_digests": list(self.attestation_digests),
                "epoch": self.epoch, "challenge": self.challenge}


@dataclass(frozen=True)
class Receipt:
    index: int      # ledger index of the appended record
    head_hex: str   # chained head hash after the append
    mac_hex: str    # service-identity binding over (index, head)

    # CCF transaction coordinates, present only for the CCF realization.
    # LocalFileAnchor and QuorumAnchor leave them None, so every existing
    # construction site keeps working unchanged.
    #
    # Both are needed because a CCF receipt can only be fetched by a
    # view-qualified transaction id: a bare sequence number is rejected with
    # HTTP 400 InvalidQueryParameterValue (confirmed against a live CCF
    # 7.0.10 service on 2026-07-30). `index` remains the ledger index the
    # protocol reasons about, which for the CCF realization is assigned by
    # the SealPoint application rather than taken from the CCF sequence
    # number, because a CCF transaction cannot learn its own sequence number
    # while it executes. See ccf_anchor.py for the full explanation.
    view: int | None = None
    seqno: int | None = None


class ReceiptInvalid(Exception):
    """The receipt does not verify against the pinned service identity."""


class Anchor:
    """Interface all anchor realizations implement."""

    def append(self, record: CommitRecord | AdmissionRecord) -> Receipt:
        raise NotImplementedError

    def verify_receipt(self, receipt: Receipt) -> bool:
        raise NotImplementedError

    def proven_prefix(self, receipt: Receipt) -> list[dict]:
        """All records up to and including the receipt's index, in order.
        Only meaningful after verify_receipt succeeded."""
        raise NotImplementedError

    def latest_epoch_hint(self) -> int:
        """Highest epoch this realization believes the ledger holds, or -1.

        UNTRUSTED, and only ever used to fill in the epoch field of an
        admission record before appending it. Recovery re-derives the epoch
        from the receipt-proven prefix afterwards and refuses on a mismatch,
        so a wrong or hostile hint costs an append and cannot produce an
        accepted recovery at the wrong epoch.

        It is part of the interface rather than something the caller digs out
        of a particular realization, because those two things differ: reading
        a local file's lines is not a capability a network anchor has, and a
        caller that reached for one got -1 from the other and then asked the
        service to open an epoch that was already taken. The default is -1,
        the empty-ledger value, which is the safe answer for a realization
        that cannot see its own history: it produces a refusal rather than a
        silent success.
        """
        return -1


def _record_line(index: int, prev_head: bytes, obj: dict) -> tuple[bytes, bytes]:
    raw = json.dumps({"index": index, "record": obj}, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    head = hashlib.sha256(prev_head + raw).digest()
    return raw, head


class LocalFileAnchor(Anchor):
    """Append-only single-file ledger with chained heads (TEST DOUBLE).

    File format: one JSON line per record. Head chain:
    head_i = SHA256(head_{i-1} || line_i), head_{-1} = 32 zero bytes.
    Receipt MAC: HMAC-SHA256(identity_key, index || head_i). Knowledge of
    identity_key models the pinned-ledger-identity check; the adversarial
    harness constructs cloned anchors with a DIFFERENT key to exercise the
    pinned-identity refusal path.
    """

    def __init__(self, path: str, identity_key: bytes):
        self._path = path
        self._key = identity_key
        if not os.path.exists(path):
            with open(path, "wb"):
                pass

    # -- internals ---------------------------------------------------------

    def _read_lines(self) -> list[bytes]:
        with open(self._path, "rb") as f:
            return [ln for ln in f.read().split(b"\n") if ln]

    def _head_at(self, lines: list[bytes], upto: int) -> bytes:
        head = b"\x00" * 32
        for ln in lines[: upto + 1]:
            head = hashlib.sha256(head + ln).digest()
        return head

    def _mac(self, index: int, head: bytes) -> str:
        msg = index.to_bytes(8, "big") + head
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()

    # -- Anchor interface --------------------------------------------------

    def append(self, record: CommitRecord | AdmissionRecord) -> Receipt:
        lines = self._read_lines()
        index = len(lines)
        prev_head = self._head_at(lines, index - 1) if lines else b"\x00" * 32
        raw, head = _record_line(index, prev_head, record.to_obj())
        with open(self._path, "ab") as f:
            f.write(raw + b"\n")
        return Receipt(index=index, head_hex=head.hex(),
                       mac_hex=self._mac(index, head))

    def verify_receipt(self, receipt: Receipt) -> bool:
        lines = self._read_lines()
        if receipt.index >= len(lines):
            return False
        head = self._head_at(lines, receipt.index)
        if head.hex() != receipt.head_hex:
            return False
        expect = self._mac(receipt.index, head)
        return hmac.compare_digest(expect, receipt.mac_hex)

    def proven_prefix(self, receipt: Receipt) -> list[dict]:
        lines = self._read_lines()
        out = []
        for ln in lines[: receipt.index + 1]:
            out.append(json.loads(ln.decode("utf-8")))
        return out

    def latest_epoch_hint(self) -> int:
        """Highest epoch in the local ledger file, or -1 if it holds none."""
        best = -1
        for ln in self._read_lines():
            rec = json.loads(ln.decode("utf-8"))["record"]
            if "epoch" in rec:
                best = max(best, rec["epoch"])
        return best


def latest_commit(prefix: list[dict]) -> dict | None:
    """The newest commit record in a receipt-proven prefix (Algorithm 2)."""
    for entry in reversed(prefix):
        if entry["record"]["type"] == "commit":
            return entry["record"]
    return None


def latest_epoch(prefix: list[dict]) -> int:
    """Highest epoch appearing in any anchored record; the successor of
    this value is the epoch a new admission opens (Algorithm 2)."""
    best = -1
    for entry in prefix:
        rec = entry["record"]
        if "epoch" in rec:
            best = max(best, rec["epoch"])
    return best
