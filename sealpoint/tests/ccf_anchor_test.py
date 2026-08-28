"""CCF anchor client: protocol logic against a fake transport, and real
receipt verification against a faithfully recorded receipt.

These tests mock the NETWORK, not the anchor, so every status-polling and
verification branch in ccf_anchor.py actually executes.

The receipt they verify is REAL. `fixtures/ccf_receipt_live.json` was captured
from a live CCF 7.0.10 service running on Google Cloud n2d SEV-SNP confidential
VMs on 2026-07-30, together with that service's identity certificate. So the
Merkle-proof walk, the node-signature check, and the endorsement chain up to
the pinned service identity are exercised on genuine cryptographic material,
offline, with no live service and no network.

The behaviours pinned here are the ones a naive client gets wrong:
  * a returned write is not a commit (must poll to Committed);
  * Invalid is definitive and must abort, not retry to the deadline;
  * a 202 with Retry-After on the receipt query must be honoured;
  * a receipt missing components, or no pinned identity, fails CLOSED;
  * a receipt that does not chain to the PINNED identity is refused, which is
    the cloned-ledger defence and cannot be tested with a placeholder cert;
  * a receipt whose claims digest does not cover the submitted record is
    refused;
  * the ledger index comes from the response BODY, not from the transaction
    id header;
  * an anchor that returns records out of order is rejected.

Run:  python -m pytest sealpoint/tests/ccf_anchor_test.py -v
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from sealpoint.anchor import CommitRecord
from sealpoint.ccf_anchor import (AnchorRejected, AnchorUnavailable,
                                  CCFAnchor, CCFConfig)

_FIXTURE = (Path(__file__).parent / "fixtures" / "ccf_receipt_live.json")
LIVE = json.loads(_FIXTURE.read_text())

# A real receipt and the real service identity that endorses it.
REAL_RECEIPT = LIVE["receipt"]
PINNED = LIVE["service_identity_pem"]

# The record that receipt actually covers. It has to be this record and not an
# arbitrary one, because the CCF application sets a claims digest over the
# canonical record bytes and the client checks it. Using any other record here
# would (correctly) be refused as a content mismatch.
_R = LIVE["record"]
REC = CommitRecord(manifest_digest_hex=_R["manifest_digest"],
                   step=_R["step"], epoch=_R["epoch"])

# Deliberately different from the seqno in the transaction id header below, so
# a test can prove the ledger index is read from the response body rather than
# parsed out of the header. The application assigns the index; CCF cannot tell
# a transaction its own sequence number while it executes.
APP_INDEX = 7
TX_VIEW, TX_SEQNO = 2, 42


def _self_signed_pem() -> str:
    """An unrelated certificate, standing in for a cloned ledger's identity."""
    d = tempfile.mkdtemp()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:secp384r1", "-nodes",
                    "-keyout", f"{d}/k.pem", "-out", f"{d}/c.pem",
                    "-days", "1", "-subj", "/CN=Cloned CCF Service"],
                   capture_output=True, check=True)
    return Path(f"{d}/c.pem").read_text()


class FakeTransport:
    """Scriptable fake CCF node. `tx_statuses` is consumed one entry per
    poll, so tests can script Pending -> Pending -> Committed."""

    def __init__(self, *, tx_statuses=None, receipt_sequence=None,
                 post_status=200, tx_header="x-ms-ccf-transaction-id",
                 records=None, app_index=APP_INDEX, post_body=None):
        self.tx_statuses = list(tx_statuses or ["Committed"])
        self.receipt_sequence = list(receipt_sequence
                                     or [(200, REAL_RECEIPT, {})])
        self.post_status = post_status
        self.tx_header = tx_header
        self.records = records or []
        self.app_index = app_index
        self.post_body = post_body
        self.tx_polls = 0
        self.posts = 0

    def post(self, path, obj):
        self.posts += 1
        headers = ({self.tx_header: f"{TX_VIEW}.{TX_SEQNO}"}
                   if self.tx_header else {})
        body = (self.post_body if self.post_body is not None
                else json.dumps({"index": self.app_index}))
        return self.post_status, body, headers

    def get(self, path):
        if path.startswith("/app/tx"):
            self.tx_polls += 1
            s = (self.tx_statuses.pop(0) if self.tx_statuses
                 else "Committed")
            return 200, json.dumps({"status": s}), {}
        if path.startswith("/app/receipt"):
            status, body, headers = (self.receipt_sequence.pop(0)
                                     if self.receipt_sequence
                                     else (200, REAL_RECEIPT, {}))
            return status, json.dumps(body) if isinstance(body, dict) \
                else body, headers
        if path.startswith("/app/sealpoint/records"):
            return 200, json.dumps(self.records), {}
        raise AssertionError(f"unexpected path {path}")


def anchor(transport, **kw):
    cfg = CCFConfig(address="https://node:8080",
                    service_identity_pem=kw.pop("pinned", PINNED),
                    commit_timeout_s=kw.pop("timeout", 1.0),
                    poll_interval_s=0.001)
    return CCFAnchor(cfg, transport=transport)


class TestCommitPointIsTheCommittedTransaction:
    """A write that returned is NOT the commit point."""

    def test_polls_until_committed(self):
        t = FakeTransport(tx_statuses=["Pending", "Pending", "Committed"])
        r = anchor(t).append(REC)
        assert r.index == APP_INDEX
        assert t.tx_polls == 3, "must keep polling while Pending"

    def test_unknown_is_treated_as_wait_not_success(self):
        t = FakeTransport(tx_statuses=["Unknown", "Committed"])
        anchor(t).append(REC)
        assert t.tx_polls == 2

    def test_invalid_aborts_immediately_rather_than_retrying(self):
        t = FakeTransport(tx_statuses=["Pending", "Invalid", "Committed"])
        with pytest.raises(AnchorRejected, match="Invalid"):
            anchor(t).append(REC)
        assert t.tx_polls == 2, ("Invalid is definitive; polling past it "
                                 "would spin on a transaction that can "
                                 "never commit")

    def test_never_committing_raises_unavailable_not_rejected(self):
        # An anchor that never commits is an OPERATIONAL failure, not a
        # security event -- it must not be counted as a refusal.
        t = FakeTransport(tx_statuses=["Pending"] * 500)
        with pytest.raises(AnchorUnavailable):
            anchor(t, timeout=0.05).append(REC)

    def test_missing_transaction_id_header_fails_closed(self):
        t = FakeTransport(tx_header=None)
        with pytest.raises(AnchorUnavailable, match="transaction id"):
            anchor(t).append(REC)

    def test_legacy_header_spelling_is_not_accepted(self):
        """`x-ccf-tx-id` never existed in any CCF release.

        CCF 1.x returned two separate headers, `x-ccf-tx-view` and
        `x-ccf-tx-seqno`, and 2.0 replaced them with the single
        `x-ms-ccf-transaction-id` (confirmed in include/ccf/http_consts.h and
        observed live on CCF 7.0.10). A client that silently accepted an
        invented spelling would treat an untracked write as committed, so the
        absence of the real header must fail closed.
        """
        t = FakeTransport(tx_header="x-ccf-tx-id")
        with pytest.raises(AnchorUnavailable, match="transaction id"):
            anchor(t).append(REC)

    def test_failed_post_is_unavailable(self):
        t = FakeTransport(post_status=503)
        with pytest.raises(AnchorUnavailable):
            anchor(t).append(REC)


class TestLedgerIndexComesFromTheBody:
    """The application assigns the ledger index, because a CCF transaction
    cannot learn its own sequence number while it executes."""

    def test_index_is_the_body_index_not_the_header_seqno(self):
        r = anchor(FakeTransport()).append(REC)
        assert r.index == APP_INDEX
        assert r.index != TX_SEQNO, ("the index must not be scraped from the "
                                     "transaction id header")

    def test_transaction_coordinates_are_recorded(self):
        # Both are needed: a receipt can only be fetched by a view-qualified
        # transaction id, and a bare seqno is rejected with HTTP 400.
        r = anchor(FakeTransport()).append(REC)
        assert (r.view, r.seqno) == (TX_VIEW, TX_SEQNO)

    def test_missing_index_fails_closed(self):
        t = FakeTransport(post_body="{}")
        with pytest.raises(AnchorUnavailable, match="ledger index"):
            anchor(t).append(REC)


class TestReceiptRetrieval:
    def test_202_retry_after_is_honoured(self):
        t = FakeTransport(receipt_sequence=[
            (202, {}, {"retry-after": "0.001"}),
            (202, {}, {"retry-after": "0.001"}),
            (200, REAL_RECEIPT, {}),
        ])
        assert anchor(t).append(REC).mac_hex == REAL_RECEIPT["signature"]

    def test_receipt_error_status_is_unavailable(self):
        t = FakeTransport(receipt_sequence=[(500, {}, {})])
        with pytest.raises(AnchorUnavailable):
            anchor(t).append(REC)


class TestPinnedIdentityFailsClosed:
    """G3 case (iii): the cloned-ledger defence."""

    @pytest.mark.parametrize("missing",
                             ["cert", "signature", "proof",
                              "leaf_components"])
    def test_receipt_missing_any_component_is_rejected(self, missing):
        bad = {k: v for k, v in REAL_RECEIPT.items() if k != missing}
        t = FakeTransport(receipt_sequence=[(200, bad, {})])
        with pytest.raises(AnchorRejected, match=missing):
            anchor(t).append(REC)

    def test_no_pinned_identity_refuses_every_receipt(self):
        t = FakeTransport()
        with pytest.raises(AnchorRejected, match="pinned service identity"):
            anchor(t, pinned="").append(REC)


class TestRealReceiptVerification:
    """Exercised on genuine cryptographic material from a live service.

    A placeholder certificate cannot test any of this: these paths only mean
    something when the signature, the Merkle proof, and the endorsement chain
    are real.
    """

    def test_real_receipt_verifies_against_the_real_pinned_identity(self):
        r = anchor(FakeTransport()).append(REC)
        # head_hex carries the Merkle root recomputed from the proof.
        assert len(r.head_hex) == 64
        int(r.head_hex, 16)  # is hex

    def test_receipt_from_a_different_identity_is_refused(self):
        """The cloned ledger. Structurally perfect, wrong endorser."""
        t = FakeTransport()
        with pytest.raises(AnchorRejected, match="pinned service identity"):
            anchor(t, pinned=_self_signed_pem()).append(REC)

    def test_tampered_proof_is_refused(self):
        tampered = dict(REAL_RECEIPT)
        tampered["proof"] = [{"left": "11" * 32}] + list(
            REAL_RECEIPT["proof"])
        t = FakeTransport(receipt_sequence=[(200, tampered, {})])
        with pytest.raises(AnchorRejected):
            anchor(t).append(REC)

    def test_record_not_covered_by_the_claims_digest_is_refused(self):
        """The receipt proves WHAT was appended, not merely that something
        was appended at that index."""
        other = CommitRecord(manifest_digest_hex=_R["manifest_digest"],
                             step=_R["step"] + 1, epoch=_R["epoch"])
        t = FakeTransport()
        with pytest.raises(AnchorRejected, match="claims digest"):
            anchor(t).append(other)

    @pytest.mark.parametrize("claims", [None, "0" * 64])
    def test_missing_or_zero_claims_digest_is_refused(self, claims,
                                                       monkeypatch):
        receipt = dict(REAL_RECEIPT)
        leaf = dict(receipt["leaf_components"])
        if claims is None:
            leaf.pop("claims_digest", None)
        else:
            leaf["claims_digest"] = claims
        receipt["leaf_components"] = leaf
        t = FakeTransport(receipt_sequence=[(200, receipt, {})])
        client = anchor(t)
        monkeypatch.setattr(client, "_verify_against_pinned_identity",
                            lambda _: "00" * 32)
        with pytest.raises(AnchorRejected, match="nonzero claims digest"):
            client.append(REC)


class TestProvenPrefixOrdering:
    """Algorithm 2 reads the prefix in ledger order; an anchor that
    reorders it must be rejected, not silently sorted."""

    def test_ordered_prefix_accepted(self):
        recs = [{"index": i, "record": {"type": "commit"}}
                for i in range(APP_INDEX + 1)]
        t = FakeTransport(records=recs)
        a = anchor(t)
        got = a.proven_prefix(a.append(REC))
        assert [e["index"] for e in got] == list(range(APP_INDEX + 1))

    def test_out_of_order_prefix_rejected(self):
        recs = [{"index": i, "record": {"type": "commit"}}
                for i in (0, 3, 1, 2)]
        t = FakeTransport(records=recs)
        a = anchor(t)
        with pytest.raises(AnchorRejected, match="out of order"):
            a.proven_prefix(a.append(REC))

    def test_prefix_with_missing_index_is_rejected(self):
        recs = [{"index": i, "record": {"type": "commit"}}
                for i in (0, 1, 3, 4, 5, 6, 7)]
        t = FakeTransport(records=recs)
        a = anchor(t)
        with pytest.raises(AnchorRejected, match="incomplete history"):
            a.proven_prefix(a.append(REC))
