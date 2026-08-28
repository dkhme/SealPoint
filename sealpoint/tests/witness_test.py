"""QuorumAnchor: does rolling back one anchor actually get DETECTED?

The supervisor review asked for "a demonstrated anchor-rollback
detection" rather than an assurance. These tests are that demonstration.
The central one physically truncates one anchor's ledger file -- the
exact thing a root operator does when it restores an old disk image --
and asserts the quorum refuses rather than silently accepting the
majority view.

Run:  python -m pytest sealpoint/tests/witness_test.py -v
"""

from __future__ import annotations

import pytest

from sealpoint.anchor import LocalFileAnchor
from sealpoint.crypto import Sealer
from sealpoint.pipeline import commit
from sealpoint.store import LocalDirStore
from sealpoint.witness import (AnchorDivergence, QuorumAnchor,
                               QuorumUnavailable)

JOB = "job-quorum"
K_J = bytes(range(32))
IDENT = b"pinned-ledger-identity-key-00000"


def _anchor(tmp_path, name):
    return LocalFileAnchor(str(tmp_path / f"{name}.jsonl"), IDENT)


@pytest.fixture
def trio(tmp_path):
    """Three anchors in three *different* trust domains."""
    members = [(f"a{i}", _anchor(tmp_path, f"a{i}"), f"domain-{i}")
               for i in range(3)]
    return QuorumAnchor(members), members, tmp_path


def _commit_some(q, store, n=3):
    sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
    for i in range(n):
        commit(sealer, store, q, step=100 + i, shards=[f"s{i}".encode()])
    return sealer


class TestQuorumHonesty:
    """The class must never let a reader assume more independence than
    the deployment actually has."""

    def test_single_domain_quorum_says_so(self, tmp_path):
        members = [(f"a{i}", _anchor(tmp_path, f"s{i}"), "gcp-only")
                   for i in range(3)]
        q = QuorumAnchor(members)
        assert q.independent_domains == 1
        assert "does not survive" in q.describe()["caveat"]

    def test_multi_domain_quorum_states_threshold_condition(self, trio):
        q, _, _ = trio
        assert q.independent_domains == 3
        assert "fails closed against fewer than threshold" in q.describe()["caveat"]
        assert "coalition controlling a threshold" in q.describe()["caveat"]


class TestHonestPath:
    def test_append_and_prefix_agree(self, trio, tmp_path):
        q, _, _ = trio
        store = LocalDirStore(str(tmp_path / "bucket"))
        _commit_some(q, store, n=3)
        # A fresh append gives a receipt whose prefix a quorum agrees on.
        from sealpoint.anchor import CommitRecord
        rec = q.append(CommitRecord("ff" * 32, step=999, epoch=0))
        assert q.verify_receipt(rec)
        pfx = q.proven_prefix(rec)
        assert pfx and pfx[-1]["record"]["step"] == 999


class TestAnchorRollbackIsDetected:
    """THE test the supervisor asked for."""

    def test_rolling_back_one_anchor_is_detected(self, trio, tmp_path):
        q, members, _ = trio
        store = LocalDirStore(str(tmp_path / "bucket"))
        _commit_some(q, store, n=3)

        # Snapshot anchor a0's ledger as it was after the FIRST commit,
        # then later restore it -- a root operator reverting a disk.
        path0 = members[0][1]._path
        with open(path0, "rb") as f:
            lines = [ln for ln in f.read().split(b"\n") if ln]
        rolled_back = b"\n".join(lines[:2]) + b"\n"   # drop later commits

        from sealpoint.anchor import CommitRecord
        rec = q.append(CommitRecord("ab" * 32, step=500, epoch=0))

        # Operator rolls a0 back AFTER the append was acknowledged.
        with open(path0, "wb") as f:
            f.write(rolled_back)

        with pytest.raises(AnchorDivergence, match="rolled back or forked"):
            q.proven_prefix(rec)

    def test_majority_is_not_silently_preferred(self, trio, tmp_path):
        """Two honest anchors and one rolled back still REFUSES.

        Taking the majority would silently tolerate an anchor
        compromise. G3 must fail closed, not vote.
        """
        q, members, _ = trio
        store = LocalDirStore(str(tmp_path / "bucket"))
        _commit_some(q, store, n=4)

        from sealpoint.anchor import CommitRecord
        rec = q.append(CommitRecord("cd" * 32, step=600, epoch=0))

        path2 = members[2][1]._path
        with open(path2, "rb") as f:
            lines = [ln for ln in f.read().split(b"\n") if ln]
        with open(path2, "wb") as f:
            f.write(b"\n".join(lines[:1]) + b"\n")

        with pytest.raises(AnchorDivergence):
            q.proven_prefix(rec)


def _inject_below_head(anchor, record: dict) -> None:
    """Splice a foreign record into one member's ledger just below its head.

    This is what a root operator with the anchor's disk can do, and unlike
    truncation it is not limited to well-formed SealPoint records. The head
    chain is deliberately NOT repaired: `LocalFileAnchor.proven_prefix`
    performs no chain check (it is a test double for a service that proves
    its own prefix), so the splice is visible to the quorum comparison and
    nothing else, which is exactly the condition FINDING-1 describes.

    Position matters and is not free to choose. A proven prefix is the
    ledger truncated at the receipt's index, so inserting anywhere at or
    below the head displaces the real head record out of the prefix. The
    member therefore ends up holding one more record than its peers while
    reporting one fewer, which is the shape P1 observed at 14 records
    against 13.
    """
    import json as _json
    with open(anchor._path, "rb") as f:
        lines = [ln for ln in f.read().split(b"\n") if ln]
    position = len(lines) - 1
    raw = _json.dumps({"index": position, "record": record}, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    lines.insert(position, raw)
    with open(anchor._path, "wb") as f:
        f.write(b"\n".join(lines) + b"\n")


class TestInsertionBelowTheHead:
    """FINDING-1, from the live P1 drill and now fixed narrowly.

    Bucketing members by their latest commit alone made every divergence
    that does not move the head invisible. P1 injected a record into one
    member, leaving it holding 14 records against the other two members'
    13 -- a genuine fork -- and the quorum reported no divergence. The
    agreement key now also carries the highest epoch in the proven prefix,
    which is the one term a recovery reads out of the history
    (`latest_epoch(prefix[:-1])` decides the epoch a recovery may open).

    See `docs/decisions/FINDING-1.md` for why the fix is deliberately
    narrow rather than a hash over the whole prefix.
    """

    def _setup(self, trio, tmp_path):
        q, members, _ = trio
        store = LocalDirStore(str(tmp_path / "bucket"))
        _commit_some(q, store, n=3)
        from sealpoint.anchor import AdmissionRecord
        rec = q.append(AdmissionRecord(
            job_id=JOB, membership=("w0",), attestation_digests=("att0",),
            epoch=1, challenge="cc" * 32))
        return q, members, rec

    def test_inserted_epoch_record_now_diverges(self, trio, tmp_path):
        """The regression test that fails against the pre-fix code.

        The injected record is an admission, and the record it displaces is
        also an admission, so the latest COMMIT every member reports is
        unchanged. Before the fix that meant nothing differed and the
        quorum returned a prefix from a forked member.
        """
        q, members, rec = self._setup(trio, tmp_path)
        _inject_below_head(members[0][1],
                           {"type": "admission", "job_id": JOB, "epoch": 7,
                            "membership": ["w0"],
                            "attestation_digests": ["att0"],
                            "challenge": "ff" * 32})
        with pytest.raises(AnchorDivergence, match="rolled back or forked"):
            q.proven_prefix(rec)

    def test_the_epoch_is_what_the_message_names(self, trio, tmp_path):
        q, members, rec = self._setup(trio, tmp_path)
        _inject_below_head(members[1][1],
                           {"type": "admission", "job_id": JOB, "epoch": 9,
                            "membership": ["w0"],
                            "attestation_digests": ["att0"],
                            "challenge": "ab" * 32})
        with pytest.raises(AnchorDivergence) as ei:
            q.proven_prefix(rec)
        assert "#9" in str(ei.value) and "#1" in str(ei.value)

    def test_same_epoch_substitution_is_still_invisible(self, trio, tmp_path):
        """The scope limit, asserted rather than left to be discovered.

        Here the injected record carries the SAME epoch as the one it
        displaces, so neither the head nor the highest epoch moves. The
        member holds a record its peers do not and reports a different
        challenge at that position, which is a genuine fork, and the narrow
        fix does not see it. That is the documented cost of not hashing the
        whole prefix, and the reason it was accepted is in
        `docs/decisions/FINDING-1.md`: full agreement would turn a member
        that merely missed an append into a guaranteed refusal.

        This test exists so the limit has a name on it, and so that anyone
        who later adopts full prefix agreement has to delete a test that
        says what they are changing.
        """
        q, members, rec = self._setup(trio, tmp_path)
        _inject_below_head(members[2][1],
                           {"type": "admission", "job_id": JOB, "epoch": 1,
                            "membership": ["w0"],
                            "attestation_digests": ["att0"],
                            "challenge": "de" * 32})
        pfx = q.proven_prefix(rec)
        assert pfx, "a same-epoch substitution is outside the fix's scope"

    def test_truncation_detection_is_unaffected(self, trio, tmp_path):
        """The behaviour the fix must not regress."""
        q, members, rec = self._setup(trio, tmp_path)
        path0 = members[0][1]._path
        with open(path0, "rb") as f:
            lines = [ln for ln in f.read().split(b"\n") if ln]
        with open(path0, "wb") as f:
            f.write(b"\n".join(lines[:2]) + b"\n")
        with pytest.raises(AnchorDivergence, match="rolled back or forked"):
            q.proven_prefix(rec)


class TestAvailabilityIsNotSecurity:
    """An unreachable anchor must never be counted as a detection."""

    def test_too_few_members_raises_unavailable_not_divergence(
            self, tmp_path):
        class Dead:
            def append(self, record):
                raise OSError("network down")

            def verify_receipt(self, r):
                return False

            def proven_prefix(self, r):
                raise OSError("network down")

        members = [("live", _anchor(tmp_path, "live"), "d1"),
                   ("dead1", Dead(), "d2"),
                   ("dead2", Dead(), "d3")]
        q = QuorumAnchor(members)
        from sealpoint.anchor import CommitRecord
        with pytest.raises(QuorumUnavailable):
            q.append(CommitRecord("ee" * 32, step=1, epoch=0))

    def test_divergence_is_not_a_recovery_refusal_subclass(self):
        """Kept distinct so RQ4 can never conflate an inconsistent
        anchor set with an ordinary refused rollback."""
        from sealpoint.recovery import RollbackRefused
        assert not issubclass(AnchorDivergence, RollbackRefused)
        assert not issubclass(QuorumUnavailable, RollbackRefused)
