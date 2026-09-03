"""Asynchronous phase two: the mechanism behind the overhead claim.

The two-phase design exists so that the training loop stalls only for
the phase-one snapshot, while sealing, digesting, upload, and the
anchored append proceed concurrently with training. Running the two
phases back to back on the caller's thread -- which is what
`storage.save_sealed` does -- is correct but forfeits exactly the
property the design is for.

This module supplies the asynchronous path:

    snap = phase_one(state_dict, ...)      # blocks; returns fast
    handle = commit_async(snap, ...)       # returns immediately
    ... training continues ...
    result = handle.wait()                 # at the next commit boundary

Design decisions worth stating, because each is a place the obvious
implementation is wrong
------------------------------------------------------------------

* **One commit in flight at a time, enforced.** A second commit starting
  while the first is unanchored would put two manifests in the air for
  one job, and the ledger would order them by whichever thread won the
  race rather than by step. `CommitScheduler` therefore refuses to start
  a commit while one is in flight, and the caller decides whether to
  wait or skip this interval. Silently overlapping them would make the
  anchored commit sequence non-monotonic in step number.

* **The background worker is a thread, not a process, and that is not
  in tension with sealpool.py.** The heavy AEAD work happens inside the
  process pool; this thread only orchestrates -- it waits on the pool,
  on the object store, and on the anchor, all of which release the GIL.
  Using a process here would mean shipping the snapshot across another
  boundary for no benefit.

* **Failures surface at `wait()`, never as a silent skip.** If phase two
  raises, the exception is re-raised to whoever waits. The caller must not
  credit an unconfirmed commit as durable; an append whose receipt could not be
  verified is indeterminate rather than proof that the record is absent.

* **The snapshot owns its own memory.** Phase one copies state out of
  whatever the trainer holds, so the trainer is free to mutate its
  tensors the moment phase one returns. Sharing a buffer with a running
  optimizer would seal a torn checkpoint, and the tags would verify.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from .anchor import Anchor
from .crypto import Sealer
from .pipeline import CommitResult, commit
from .store import ObjectStore


@dataclass
class Snapshot:
    """Phase-one output: rank-local plaintext shards, already copied out
    of the trainer's own memory, plus the layout DCP will need."""
    step: int
    shards: list[bytes]
    layout: dict = field(default_factory=dict)

    @property
    def nbytes(self) -> int:
        return sum(len(s) for s in self.shards)


class CommitInFlight(Exception):
    """A commit is already running; starting another would put two
    unanchored manifests in the air for one job."""


class AsyncCommitHandle:
    """Handle on a phase two running in the background."""

    def __init__(self, step: int):
        self.step = step
        self._done = threading.Event()
        self._result: CommitResult | None = None
        self._error: BaseException | None = None

    # -- producer side (background thread) ---------------------------------

    def _finish(self, result: CommitResult | None,
                error: BaseException | None) -> None:
        self._result = result
        self._error = error
        self._done.set()

    # -- consumer side (training thread) -----------------------------------

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def wait(self, timeout: float | None = None) -> CommitResult:
        """Block until phase two finishes and re-raise any failure.

        The caller must not credit an unconfirmed commit as durable, even when
        the service-side append outcome is indeterminate.
        """
        if not self._done.wait(timeout):
            raise TimeoutError(
                f"phase two for step {self.step} still in flight")
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


class CommitScheduler:
    """Runs phase two off the training thread, one commit at a time.

    Typical use in a training loop:

        sched = CommitScheduler(sealer, store, anchor, seal_pool=pool)
        for step in ...:
            train_one_step()
            if step % interval == 0:
                snap = phase_one(...)          # brief stall
                sched.submit(snap)             # returns immediately
        sched.drain()                          # before shutdown/eviction
    """

    def __init__(self, sealer: Sealer, store: ObjectStore, anchor: Anchor,
                 *, seal_pool=None):
        self._sealer = sealer
        self._store = store
        self._anchor = anchor
        self._pool = seal_pool
        self._lock = threading.Lock()
        self._current: AsyncCommitHandle | None = None
        self._thread: threading.Thread | None = None

    @property
    def in_flight(self) -> AsyncCommitHandle | None:
        with self._lock:
            if self._current is not None and not self._current.done:
                return self._current
            return None

    def submit(self, snapshot: Snapshot) -> AsyncCommitHandle:
        """Start phase two in the background and return at once.

        Raises CommitInFlight if the previous commit has not finished.
        The caller decides: wait for it, or skip this interval and try
        again at the next one. We do not decide for them, because the
        right answer depends on whether the interval is a security
        parameter for that deployment.
        """
        with self._lock:
            if self._current is not None and not self._current.done:
                raise CommitInFlight(
                    f"commit for step {self._current.step} is still in "
                    f"flight; cannot start step {snapshot.step}")
            handle = AsyncCommitHandle(snapshot.step)
            self._current = handle

        def _run() -> None:
            try:
                result = commit(self._sealer, self._store, self._anchor,
                                step=snapshot.step, shards=snapshot.shards,
                                layout=snapshot.layout,
                                seal_pool=self._pool)
                handle._finish(result, None)
            except BaseException as exc:  # noqa: BLE001 -- re-raised at wait()
                handle._finish(None, exc)

        t = threading.Thread(target=_run, name=f"sealpoint-commit-"
                                               f"{snapshot.step}",
                             daemon=True)
        self._thread = t
        t.start()
        return handle

    def drain(self, timeout: float | None = None) -> CommitResult | None:
        """Wait for any in-flight commit. Call before a planned shutdown
        or on a preemption notice: an unanchored commit is debris, so
        letting the process exit with one in flight discards the work it
        represents."""
        h = self.in_flight
        if h is None:
            return None
        return h.wait(timeout)
