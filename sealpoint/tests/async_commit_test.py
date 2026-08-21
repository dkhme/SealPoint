"""Asynchronous phase two: does it actually get off the critical path?

The abstract's overhead claim rests on phase two overlapping training.
A test that only checked "the commit eventually lands" would pass on a
synchronous implementation, so the central test here measures that
submit() RETURNS while the commit is still running, and that useful work
proceeds in the meantime.

Run:  python -m pytest sealpoint/tests/async_commit_test.py -v
"""

from __future__ import annotations

import threading
import time

import pytest

from sealpoint.anchor import Anchor, LocalFileAnchor, Receipt
from sealpoint.async_commit import (CommitInFlight, CommitScheduler,
                                    Snapshot)
from sealpoint.crypto import Sealer
from sealpoint.recovery import recover
from sealpoint.store import LocalDirStore

JOB = "job-async"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"


@pytest.fixture
def env(tmp_path):
    store = LocalDirStore(str(tmp_path / "bucket"))
    anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"), IDENTITY)
    sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
    return sealer, store, anchor


class SlowAnchor(Anchor):
    """Wraps a real anchor and makes the append take a known, visible
    amount of time, so 'did the caller get control back' is measurable
    rather than a race."""

    def __init__(self, inner, delay_s: float):
        self._inner = inner
        self._delay = delay_s
        self.append_started = threading.Event()

    def append(self, record):
        self.append_started.set()
        time.sleep(self._delay)
        return self._inner.append(record)

    def verify_receipt(self, receipt: Receipt) -> bool:
        return self._inner.verify_receipt(receipt)

    def proven_prefix(self, receipt: Receipt):
        return self._inner.proven_prefix(receipt)


def test_submit_returns_before_phase_two_completes(env):
    """THE test: submit() must hand control back while the commit runs.
    On a synchronous implementation this fails."""
    sealer, store, anchor = env
    slow = SlowAnchor(anchor, delay_s=0.5)
    sched = CommitScheduler(sealer, store, slow)

    snap = Snapshot(step=100, shards=[b"a" * 1024, b"b" * 1024])
    t0 = time.perf_counter()
    handle = sched.submit(snap)
    elapsed = time.perf_counter() - t0

    assert elapsed < 0.2, (
        f"submit() blocked for {elapsed:.3f}s; phase two is not off the "
        f"critical path")
    assert not handle.done, "commit finished suspiciously fast"

    # The training thread genuinely proceeds while the commit runs.
    assert slow.append_started.wait(timeout=2.0)
    assert not handle.done

    result = handle.wait(timeout=5.0)
    assert result.committed


def test_the_commit_actually_lands_and_recovers(env):
    sealer, store, anchor = env
    sched = CommitScheduler(sealer, store, anchor)
    shards = [b"weights-0", b"weights-1"]
    sched.submit(Snapshot(step=200, shards=shards,
                          layout={"world_size": 2})).wait(timeout=5.0)

    st = recover(K_J, JOB, ("w0",), ("att0",), anchor, store)
    assert st.shards == shards
    assert st.step == 200


def test_second_commit_while_one_is_in_flight_is_refused(env):
    """Two unanchored manifests in the air for one job would let the
    ledger order commits by thread race rather than by step."""
    sealer, store, anchor = env
    slow = SlowAnchor(anchor, delay_s=0.4)
    sched = CommitScheduler(sealer, store, slow)

    first = sched.submit(Snapshot(step=300, shards=[b"x"]))
    with pytest.raises(CommitInFlight, match="still in flight"):
        sched.submit(Snapshot(step=301, shards=[b"y"]))
    first.wait(timeout=5.0)

    # Once it has landed, the next commit is accepted.
    sched.submit(Snapshot(step=301, shards=[b"y"])).wait(timeout=5.0)


def test_phase_two_failure_is_reraised_at_wait_not_swallowed(env):
    """A commit that failed to anchor did not happen. A training loop
    that never learns this believes it has durability it does not."""
    sealer, store, anchor = env

    class BrokenAnchor(SlowAnchor):
        def append(self, record):
            raise RuntimeError("anchor exploded")

    sched = CommitScheduler(sealer, store, BrokenAnchor(anchor, 0))
    handle = sched.submit(Snapshot(step=400, shards=[b"z"]))
    with pytest.raises(RuntimeError, match="anchor exploded"):
        handle.wait(timeout=5.0)


def test_drain_waits_for_the_in_flight_commit(env):
    """Called on a preemption notice: exiting with a commit in flight
    would discard the work that commit represents."""
    sealer, store, anchor = env
    slow = SlowAnchor(anchor, delay_s=0.3)
    sched = CommitScheduler(sealer, store, slow)

    sched.submit(Snapshot(step=500, shards=[b"q"]))
    result = sched.drain(timeout=5.0)
    assert result is not None and result.committed
    assert sched.in_flight is None
    assert sched.drain(timeout=1.0) is None  # nothing left to drain


def test_wait_timeout_reports_still_in_flight(env):
    sealer, store, anchor = env
    slow = SlowAnchor(anchor, delay_s=1.0)
    sched = CommitScheduler(sealer, store, slow)
    handle = sched.submit(Snapshot(step=600, shards=[b"w"]))
    with pytest.raises(TimeoutError, match="still in flight"):
        handle.wait(timeout=0.05)
    handle.wait(timeout=5.0)
