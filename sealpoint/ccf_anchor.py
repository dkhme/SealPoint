"""CCF-backed freshness anchor (the deployment realization).

This is the client half of the anchor the paper specifies: a CCF service
running on three n2d SEV-SNP confidential VMs, governed by the job owner.
`LocalFileAnchor` in anchor.py reproduces the same interface for tests
and is explicitly a test double; this module is what talks to the real
thing.

Status: validated against a LIVE CCF 7.0.10 service on 2026-07-30, running
on Google Cloud n2d SEV-SNP confidential VMs. Both former VERIFY markers are
resolved by observation rather than by guess (the transaction-id header name,
and the requirement that a receipt be named by a view-qualified transaction
id), and `_verify_against_pinned_identity` performs full receipt verification
using CCF's own `ccf.receipt` primitives.

One limitation to carry into any claim: CCF was deployed in its virtual
platform configuration, so the anchor NODES are not hardware-attested. The
receipt cryptography, the pinned-identity check, and the cloned-ledger
refusal are all real and were exercised live; what is absent is an
attestation binding the CCF binary to the SEV-SNP hardware it runs on. See
docs/gcp_p1_p6_report.md.

Three things this client gets right that a naive one would not
----------------------------------------------------------------

1. **A write that returned is not a commit.** CCF acknowledges a write
   immediately, assigns it a transaction ID (`view.seqno`), and only
   later reaches `Committed` status. SealPoint's atomic commit point is
   the *committed* append, so `append()` polls `GET /app/tx` until the
   status is `Committed` and refuses to return a receipt before then.
   Treating the HTTP 200 as the commit point would declare a checkpoint
   to exist while the ledger could still lose it in a view change.

2. **`Invalid` is not a timeout.** CCF distinguishes `Pending` (wait),
   `Committed` (done), `Unknown` (this node has not seen it), and
   `Invalid` (it can never commit, e.g. after a view change). `Invalid`
   is a definitive failure and must abort rather than retry, or a
   commit that can never land would spin until its deadline.

3. **The receipt is verified against the PINNED service identity.** The
   receipt carries a node certificate endorsed by the service identity;
   verifying only that the receipt is internally well-formed would
   accept a cloned ledger, which is precisely the attack the paper's
   G3 case (iii) covers. The service identity is pinned in the measured
   worker image, so this client is constructed with it and never
   discovers it from the network.

Required server-side contract
-----------------------------
The CCF application must expose, in addition to the standard
`GET /app/tx` and `GET /app/receipt`:

    POST /app/sealpoint/records      body: the record object
        -> 200 with the CCF transaction ID header, appending the record
           to the ledger.

    GET  /app/sealpoint/records?from=<seqno>&to=<seqno>
        -> the ordered records in that range, so recovery can obtain the
           receipt-proven prefix Algorithm 2 requires.

That application is written and lives in `ccf_app/` as a CCF JavaScript
bundle (`app.json` plus `src/sealpoint.js`), deployed by a `set_js_app`
governance proposal.

One deviation from the contract as originally specified, forced by the
platform: the record index is assigned by the application, not taken from the
CCF sequence number. A CCF transaction cannot learn its own sequence number
while it executes, because the sequence number is assigned after execution.
The application therefore keeps a monotonic counter and returns it in the
response body, while the CCF transaction id continues to travel in the
response header and is what names a receipt. Append-only ordering, the
receipt-proven prefix, and the incarnation numbering are all unaffected.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from .anchor import Anchor, AdmissionRecord, CommitRecord, Receipt

# CCF transaction status values, per the CCF documentation.
_COMMITTED = "Committed"
_PENDING = "Pending"
_UNKNOWN = "Unknown"
_INVALID = "Invalid"


class AnchorUnavailable(Exception):
    """The anchor could not be reached or did not commit in time.

    Deliberately distinct from a refusal: an unreachable anchor is an
    operational failure that must fail the commit closed (the checkpoint
    simply does not exist yet), never a security event to be counted
    among RQ4's refusals.
    """


class AnchorRejected(Exception):
    """The anchor answered, but the answer cannot be trusted -- a bad
    receipt signature, an unpinned service identity, or a transaction
    CCF reports as Invalid."""


@dataclass(frozen=True)
class CCFConfig:
    address: str                 # https://<node>:<port>
    service_identity_pem: str    # PINNED in the measured worker image
    client_cert: str | None = None
    client_key: str | None = None
    commit_timeout_s: float = 10.0
    poll_interval_s: float = 0.05

    # `service_identity_pem` holds the certificate TEXT, because that is what
    # gets pinned in a measured image and what receipt verification needs.
    # The HTTP layer separately needs a file on disk to use as its TLS trust
    # store. Give that path here when one exists; when it does not, the
    # transport writes the pinned text to a private temporary file so the two
    # can never disagree about which identity is trusted.
    service_identity_path: str | None = None


class CCFAnchor(Anchor):
    """Anchor backed by a CCF service.

    `transport` exists so the protocol logic can be tested without a
    live service; production passes None and gets a requests-based
    transport. It is not a mock of the anchor -- it is a mock of the
    network only, so every status-polling and verification path in this
    file is exercised.
    """

    def __init__(self, config: CCFConfig, transport=None):
        self._cfg = config
        self._t = transport or _RequestsTransport(config)

    # -- Anchor interface --------------------------------------------------

    def append(self, record: CommitRecord | AdmissionRecord) -> Receipt:
        """Append and wait for CCF to report the transaction Committed."""
        obj = record.to_obj()
        status, body, headers = self._t.post("/app/sealpoint/records", obj)
        if status != 200:
            raise AnchorUnavailable(
                f"append rejected with HTTP {status}: {body!r}")

        # RESOLVED 2026-07-30 against a live CCF 7.0.10 service: the header is
        # `x-ms-ccf-transaction-id`, carrying "<view>.<seqno>". The alternative
        # spelling `x-ccf-tx-id` never existed in any CCF release (CCF 1.x used
        # two separate headers, x-ccf-tx-view and x-ccf-tx-seqno, replaced by
        # this single header in 2.0), so it is no longer consulted.
        tx_id = headers.get("x-ms-ccf-transaction-id")
        if not tx_id:
            raise AnchorUnavailable(
                "CCF did not return a transaction id; cannot establish "
                "the commit point")
        try:
            view_s, seqno_s = tx_id.split(".")
            view, seqno = int(view_s), int(seqno_s)
        except ValueError:
            raise AnchorUnavailable(
                f"unparseable CCF transaction id {tx_id!r}; expected "
                f"'<view>.<seqno>'") from None

        # The ledger index is assigned by the SealPoint CCF application and
        # returned in the body, NOT taken from the CCF sequence number. A CCF
        # transaction cannot learn its own sequence number while it executes,
        # so the application keeps a monotonic counter. The distinction is
        # deliberate and is documented in ccf_app/src/sealpoint.js.
        try:
            index = int((json.loads(body) if isinstance(body, str)
                         else body)["index"])
        except (ValueError, KeyError, TypeError):
            raise AnchorUnavailable(
                f"append response did not carry a ledger index: {body!r}"
            ) from None

        self._await_commit(tx_id)
        receipt_obj = self._fetch_receipt(tx_id)
        root = self._verify_against_pinned_identity(receipt_obj)

        # The application sets a claims digest over the canonical record
        # bytes, so a verified receipt proves WHAT was appended rather than
        # only that some transaction occupied that index. Checking it here
        # closes the gap between "a receipt exists at this index" and "this
        # is a receipt for this record".
        self._check_record_binding(receipt_obj, obj)

        return Receipt(index=index, head_hex=root,
                       mac_hex=receipt_obj.get("signature", ""),
                       view=view, seqno=seqno)

    def verify_receipt(self, receipt: Receipt) -> bool:
        """Receipts returned by append() are already verified against the
        pinned identity; this re-checks a receipt held later."""
        if receipt.view is None or receipt.seqno is None:
            # Without the view there is no way to name the transaction to
            # CCF, and guessing one would either fail or, worse, name a
            # different transaction that happens to share the sequence
            # number across a view change. Fail closed.
            return False
        try:
            obj = self._fetch_receipt(f"{receipt.view}.{receipt.seqno}")
            self._verify_against_pinned_identity(obj)
            return obj.get("signature", "") == receipt.mac_hex
        except (AnchorRejected, AnchorUnavailable):
            return False

    def proven_prefix(self, receipt: Receipt) -> list[dict]:
        deadline = time.monotonic() + self._cfg.commit_timeout_s
        status = body = None
        while time.monotonic() < deadline:
            status, body, headers = self._t.get(
                f"/app/sealpoint/records?from=0&to={receipt.index}")
            if status == 200:
                break
            if status == 202:
                # Same historical-query contract as the receipt endpoint.
                delay = float(headers.get("retry-after", 0.1) or 0.1)
                time.sleep(min(delay, self._cfg.poll_interval_s * 10))
                continue
            raise AnchorUnavailable(
                f"prefix query failed with HTTP {status}")
        if status != 200:
            raise AnchorUnavailable(
                f"prefix query did not complete within "
                f"{self._cfg.commit_timeout_s}s (last status {status})")
        records = json.loads(body) if isinstance(body, str) else body
        # The server returns records in ledger order; Algorithm 2 depends
        # on that ordering, so assert it rather than assume it.
        out = [{"index": r["index"], "record": r["record"]}
               for r in records]
        if [e["index"] for e in out] != sorted(e["index"] for e in out):
            raise AnchorRejected("anchor returned records out of order")
        expected = list(range(receipt.index + 1))
        if [e["index"] for e in out] != expected:
            raise AnchorRejected(
                "anchor returned an incomplete history through the receipt "
                f"index (expected {expected}, got "
                f"{[e['index'] for e in out]})")
        return out

    def latest_epoch_hint(self) -> int:
        """Ask the service for the highest epoch it holds.

        The base implementation returns -1, the empty-ledger value, which
        against a service whose ledger is NOT empty makes a recovery ask to
        open an epoch already taken. The app enforces the successor epoch
        transactionally and refuses, so the failure is loud rather than
        silent, but the append is wasted and the recovery cannot proceed.

        The value stays untrusted: `recover` re-derives the epoch from the
        receipt-proven prefix and refuses on a mismatch. All this does is let
        the client write a plausible epoch in the first place, which is why a
        failure to read the head is not fatal here. Returning -1 on an
        unreachable head leaves the caller exactly where the old behaviour
        left it, and the append that follows will refuse.
        """
        try:
            status, body, _ = self._t.get("/app/sealpoint/head")
        except Exception:                       # noqa: BLE001
            return -1
        if status != 200:
            return -1
        head = json.loads(body) if isinstance(body, str) else body
        value = head.get("max_epoch", -1)
        return value if isinstance(value, int) else -1

    # -- internals ---------------------------------------------------------

    def _await_commit(self, tx_id: str) -> None:
        """Poll GET /app/tx until Committed. Pending waits; Invalid and
        Unknown-past-deadline abort."""
        deadline = time.monotonic() + self._cfg.commit_timeout_s
        last = None
        while time.monotonic() < deadline:
            status, body, _ = self._t.get(
                f"/app/tx?transaction_id={tx_id}")
            if status != 200:
                raise AnchorUnavailable(
                    f"tx status query failed with HTTP {status}")
            obj = json.loads(body) if isinstance(body, str) else body
            last = obj.get("status")
            if last == _COMMITTED:
                return
            if last == _INVALID:
                # Definitive: this transaction can never commit.
                raise AnchorRejected(
                    f"CCF reports transaction {tx_id} Invalid; it will "
                    f"never commit")
            # Pending or Unknown: keep waiting.
            time.sleep(self._cfg.poll_interval_s)
        raise AnchorUnavailable(
            f"transaction {tx_id} did not reach Committed within "
            f"{self._cfg.commit_timeout_s}s (last status {last})")

    def _fetch_receipt(self, tx_id: str) -> dict:
        """GET /app/receipt, honouring the 202 + Retry-After that CCF
        returns while a historical query is still being served."""
        deadline = time.monotonic() + self._cfg.commit_timeout_s
        while time.monotonic() < deadline:
            status, body, headers = self._t.get(
                f"/app/receipt?transaction_id={tx_id}")
            if status == 200:
                return json.loads(body) if isinstance(body, str) else body
            if status == 202:
                delay = float(headers.get("retry-after", 0.1) or 0.1)
                time.sleep(min(delay, self._cfg.poll_interval_s * 10))
                continue
            raise AnchorUnavailable(
                f"receipt query failed with HTTP {status}")
        raise AnchorUnavailable(f"receipt for {tx_id} not available in time")

    @staticmethod
    def _canonical_record_bytes(obj: dict) -> bytes:
        """Byte-identical to canonical_bytes() in ccf_app/src/sealpoint.js.

        The separators and ensure_ascii settings are load-bearing:
        JavaScript's JSON.stringify emits no spaces and does not escape
        non-ASCII, and Python's defaults do both. A mismatch here would make
        every claims-digest check fail for a reason that looks like tampering.
        """
        ordered = {k: obj[k] for k in sorted(obj)}
        return json.dumps(ordered, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")

    def _check_record_binding(self, receipt_obj: dict, obj: dict) -> None:
        """Confirm the receipt's claims digest covers this exact record."""
        lc = receipt_obj.get("leaf_components") or {}
        claims = lc.get("claims_digest")
        if not claims or set(claims) == {"0"}:
            raise AnchorRejected(
                "receipt lacks a nonzero claims digest binding the exact "
                "submitted record")
        want = hashlib.sha256(self._canonical_record_bytes(obj)).hexdigest()
        if want != claims:
            raise AnchorRejected(
                "receipt claims digest does not cover the record that was "
                f"submitted (expected {want}, receipt carries {claims})")

    def _verify_against_pinned_identity(self, receipt_obj: dict) -> str:
        """Full CCF receipt verification. Returns the Merkle root.

        This is the cloned-ledger defence (paper G3 case iii). The five steps
        are the ones CCF documents, and the cryptography is CCF's own
        `ccf.receipt` rather than a reimplementation:

          1. digest `commit_evidence` to get its digest;
          2. leaf = SHA256(write_set_digest || commit_evidence_digest ||
             claims_digest);
          3. walk `proof` from the leaf to the root;
          4. verify `signature` over the root under the signing node's
             certificate;
          5. check that node certificate chains to the PINNED service
             identity, through `service_endorsements` when the service has
             been through a recovery.

        Step 5 is the one that matters for G3: a cloned ledger produces a
        structurally perfect receipt that fails here, because its node
        certificate is endorsed by a different service identity. Verified
        against a live CCF 7.0.10 service on 2026-07-30, including the
        negative case.

        Signature transactions are a documented special case: `proof` is
        empty and `leaf` carries the value signed directly, so there are no
        leaf components to combine.

        Fails closed. Any missing component, or an unconfigured pinned
        identity, is a refusal rather than a pass.
        """
        if not self._cfg.service_identity_pem:
            raise AnchorRejected(
                "no pinned service identity configured; refusing to "
                "trust any receipt")

        for field in ("cert", "signature", "proof"):
            if field not in receipt_obj:
                raise AnchorRejected(
                    f"receipt missing required field {field!r}")
        is_signature_receipt = "leaf" in receipt_obj
        if not is_signature_receipt and "leaf_components" not in receipt_obj:
            raise AnchorRejected(
                "receipt carries neither 'leaf' nor 'leaf_components'")

        # Imported lazily so this module stays importable, and the test
        # suite runnable, without the `ccf` package installed. The runtime
        # keeps its stdlib-only property; `ccf` is needed only where a real
        # receipt is verified.
        try:
            import ccf.receipt  # noqa: PLC0415
            from cryptography.x509 import (  # noqa: PLC0415
                load_pem_x509_certificate)
        except ImportError as exc:
            raise AnchorRejected(
                "receipt verification requires the 'ccf' package and "
                "'cryptography'; refusing to accept a receipt that cannot "
                f"be verified ({exc})") from exc

        if is_signature_receipt:
            leaf = receipt_obj["leaf"]
        else:
            lc = receipt_obj["leaf_components"]
            for part in ("write_set_digest", "commit_evidence"):
                if part not in lc:
                    raise AnchorRejected(
                        f"receipt leaf_components missing {part!r}")
            write_set_digest = bytes.fromhex(lc["write_set_digest"])
            commit_evidence_digest = hashlib.sha256(
                lc["commit_evidence"].encode()).digest()
            claims_digest = (bytes.fromhex(lc["claims_digest"])
                             if "claims_digest" in lc else b"")
            leaf = hashlib.sha256(
                write_set_digest + commit_evidence_digest + claims_digest
            ).digest().hex()

        try:
            root = ccf.receipt.root(leaf, receipt_obj["proof"])
            node_cert = load_pem_x509_certificate(
                receipt_obj["cert"].encode())
            ccf.receipt.verify(root, receipt_obj["signature"], node_cert)
            service_cert = load_pem_x509_certificate(
                self._cfg.service_identity_pem.encode()
                if isinstance(self._cfg.service_identity_pem, str)
                else self._cfg.service_identity_pem)
            endorsements = [
                load_pem_x509_certificate(e.encode())
                for e in receipt_obj.get("service_endorsements", []) or []]
            ccf.receipt.check_endorsements(
                node_cert, service_cert, endorsements)
        except AnchorRejected:
            raise
        except Exception as exc:  # noqa: BLE001
            # Every failure here is a refusal, not an availability problem:
            # the anchor answered and the answer did not verify.
            raise AnchorRejected(
                f"receipt failed verification against the pinned service "
                f"identity: {type(exc).__name__}: {exc}") from exc

        return root


class _RequestsTransport:
    """HTTP transport over mutually-authenticated TLS. Imported lazily so
    the module stays importable (and the test suite runnable) without
    `requests` installed."""

    def __init__(self, cfg: CCFConfig):
        self._cfg = cfg
        self._session = None
        self._ca_path = None

    def _trust_store_path(self) -> str:
        """A filesystem path holding the PINNED service identity.

        Uses the configured path when given. Otherwise materialises the
        pinned certificate text into a private temporary file, so the TLS
        trust store and the receipt-verification anchor are the same bytes by
        construction rather than by convention.
        """
        if self._cfg.service_identity_path:
            return self._cfg.service_identity_path
        if self._ca_path is None:
            import os  # noqa: PLC0415
            import tempfile  # noqa: PLC0415
            fd, path = tempfile.mkstemp(prefix="sealpoint_ccf_ca_",
                                        suffix=".pem")
            with os.fdopen(fd, "w") as fh:
                fh.write(self._cfg.service_identity_pem)
            os.chmod(path, 0o600)
            self._ca_path = path
        return self._ca_path

    def _sess(self):
        if self._session is None:
            import requests  # lazy
            s = requests.Session()
            s.verify = self._trust_store_path()
            if self._cfg.client_cert and self._cfg.client_key:
                s.cert = (self._cfg.client_cert, self._cfg.client_key)
            self._session = s
        return self._session

    def get(self, path: str):
        r = self._sess().get(self._cfg.address + path, timeout=10)
        return r.status_code, r.text, {k.lower(): v for k, v in
                                       r.headers.items()}

    def post(self, path: str, obj: dict):
        r = self._sess().post(self._cfg.address + path, json=obj,
                              timeout=10)
        return r.status_code, r.text, {k.lower(): v for k, v in
                                       r.headers.items()}
