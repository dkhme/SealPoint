"""Elastic re-admission drill tests (P5).

Assert that a re-admission is a genuine membership change, not a relabel: a
new epoch, a new incarnation from the receipt index, a changed membership
tuple, cross-incarnation key isolation, and a working resume commit. The
underlying replay defence (a stale admission receipt is refused) is exercised
by the adversarial harness; here the focus is the drill's own invariants.
"""

from __future__ import annotations

import hashlib
import os

from ..anchor import LocalFileAnchor
from ..bench.readmission import readmission_drill
from ..recovery import recover
from ..store import LocalDirStore

_JOB_KEY = hashlib.sha256(b"readmission-test-job-key").digest()
_ID_KEY = b"y" * 32


def _mk(tmp_path):
    store = LocalDirStore(os.path.join(str(tmp_path), "store"))
    anchor = LocalFileAnchor(os.path.join(str(tmp_path), "ledger"), _ID_KEY)
    return store, anchor


def test_readmission_is_a_real_membership_change(tmp_path):
    store, anchor = _mk(tmp_path)
    rep = readmission_drill(
        _JOB_KEY, "jobRA", anchor, store,
        membership_before=("A", "B"),
        membership_after=("A", "C"),          # B evicted, C re-provisioned
        attest_after=("attA", "attC-fresh"),
        step=1000, shards_per_rank=2)

    assert rep["membership_changed"] is True
    assert rep["epoch_advanced"] is True and rep["new_epoch"] == 1
    assert rep["new_incarnation"] >= 1        # ledger index of the admission
    assert rep["recovered_shards"] == rep["expected_shards"] == 4
    # a new-incarnation key must not open a prior-incarnation shard.
    assert rep["new_incarnation_key_isolated"] is True
    assert rep["resumed_committed"] is True


def test_resume_commit_is_recoverable_under_new_incarnation(tmp_path):
    store, anchor = _mk(tmp_path)
    readmission_drill(
        _JOB_KEY, "jobRB", anchor, store,
        membership_before=("A", "B"), membership_after=("A", "C"),
        attest_after=("attA", "attC"), step=500, shards_per_rank=2)
    # a fresh recovery now lands on the RESUMED commit (step 501), sealed under
    # the new incarnation, and reconstructs its whole cross-rank set.
    rs = recover(_JOB_KEY, "jobRB", ("A", "C"), ("attA", "attC"), anchor, store)
    assert rs.step == 501
    assert len(rs.shards) == 4
