"""Parallel phase-two sealing over a persistent worker-process pool.

Why processes and not threads
-----------------------------
Measured, not assumed (`scripts/probe_seal_parallelism.py`): a thread
pool delivers 0.98x on AEAD sealing, because `cryptography` 49's
Rust/pyo3 backend holds the interpreter lock across
`AESGCMSIV.encrypt`. The same pool scales SHA-256 by 4.52x over the
identical shards, so neither the machine nor the pool is the limit --
the binding is. Worker processes reach 5.07x on eight workers.

Two implementation details are load-bearing rather than incidental:

* **Shared memory, not pickling.** A rank's state is tens of gigabytes;
  handing shards to workers as arguments would copy all of it through
  pickle. Workers instead read their slice out of a `SharedMemory`
  block by offset. Only ciphertext comes back.

* **The pool is persistent.** Process startup dominates a small payload
  -- a cold pool measures *slower* than threads -- so the pool is
  created once per job and reused across every commit. Creating it per
  commit would reproduce exactly the wrong conclusion.

Key handling: worker processes receive the incarnation key through the
pool initializer. Every worker lives inside the same TDX trust domain as
the trainer, so this does not widen the trust boundary of
Section~\\ref{sec:threat}; the key never crosses it. On a machine where
process creation is unavailable, the pool degrades to serial sealing,
which is correct but slow, and says so via `strategy`.
"""

from __future__ import annotations

import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from multiprocessing import shared_memory

from .crypto import Sealer

# Per-worker state, set once by the initializer.
_W: dict = {}


def _init_worker(job_key: bytes, job_id: str, epoch: int, incarnation: int,
                 ablation_bare_gcm: bool) -> None:
    _W["sealer"] = Sealer(job_key, job_id, epoch, incarnation,
                          ablation_bare_gcm=ablation_bare_gcm)


def _seal_slice(task: tuple[str, int, int, int, int]) -> tuple[int, bytes]:
    """Runs in a worker process: read one shard out of shared memory,
    seal it, return the ciphertext. Plaintext never gets pickled."""
    shm_name, offset, length, step, index = task
    shm = shared_memory.SharedMemory(name=shm_name)
    try:
        plaintext = bytes(shm.buf[offset:offset + length])
        return index, _W["sealer"].seal(step, index, plaintext)
    finally:
        shm.close()


def _unseal_slice(task: tuple[str, int, int, int, int, int]) -> tuple[int, int]:
    """Runs in a worker process: verify-and-decrypt one shard IN PLACE
    inside the shared block, and return only its plaintext length.

    Two decisions here are deliberate:

    * **In place.** An AEAD plaintext is exactly the tag length shorter
      than its ciphertext, so it always fits in the slot the ciphertext
      occupied. Decrypting in place avoids a second shared block, which
      on a 21 GiB rank state would be 21 GiB of extra resident memory at
      the worst moment to ask for it, immediately after provisioning.
      Slots never overlap and the ciphertext is copied out before the
      write, so there is no aliasing hazard.

    * **A length, not the plaintext.** Returning plaintext would pickle
      the whole state back through a pipe, which is the cost the pool
      exists to avoid.

    A length of -1 means authentication failed. The caller turns that
    into the named refusal, so the refusal predicate stays in
    `recovery.recover` where the paper's Algorithm 2 puts it. Any
    exception counts, which matches the serial path's behaviour of
    treating every failure of `unseal` as a refusal.
    """
    shm_name, offset, length, step, index, pos = task
    shm = shared_memory.SharedMemory(name=shm_name)
    try:
        ciphertext = bytes(shm.buf[offset:offset + length])
        try:
            plaintext = _W["sealer"].unseal(step, index, ciphertext)
        except Exception:  # noqa: BLE001
            return pos, -1
        shm.buf[offset:offset + len(plaintext)] = plaintext
        return pos, len(plaintext)
    finally:
        shm.close()


@dataclass
class SealPoolStats:
    strategy: str          # "processes" | "serial"
    workers: int
    shards: int
    plaintext_bytes: int


class SealPool:
    """Persistent sealing pool. Create once per incarnation, reuse for
    every commit, close at eviction.

    Usage mirrors Sealer so pipeline.commit can take either:
        with SealPool(sealer, workers=8) as pool:
            ciphertexts = pool.seal_all(step, shards)
    """

    def __init__(self, sealer: Sealer, *, workers: int | None = None,
                 job_key: bytes | None = None):
        self._sealer = sealer
        self._job_key = job_key
        self._workers = workers or min(8, os.cpu_count() or 1)
        self._pool: ProcessPoolExecutor | None = None
        self.last_stats: SealPoolStats | None = None

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "SealPool":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def start(self) -> None:
        """Spin the pool up eagerly, so its startup cost is paid once at
        job start rather than being charged to the first commit."""
        if self._pool is not None or self._job_key is None:
            return
        try:
            self._pool = ProcessPoolExecutor(
                max_workers=self._workers,
                initializer=_init_worker,
                initargs=(self._job_key, self._sealer.job_id,
                          self._sealer.epoch, self._sealer.incarnation,
                          self._sealer.ablation_bare_gcm))
        except (OSError, ValueError):
            # No process creation available; fall back to serial sealing.
            self._pool = None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None

    # -- sealing -----------------------------------------------------------

    def seal_all(self, step: int, shards: list[bytes]) -> list[bytes]:
        """Seal every shard of one commit. Returns ciphertexts in
        shard-index order (the order the manifest and the nonces use)."""
        total = sum(len(s) for s in shards)

        if self._pool is None or not shards:
            out = [self._sealer.seal(step, i, s)
                   for i, s in enumerate(shards)]
            self.last_stats = SealPoolStats("serial", 1, len(shards), total)
            return out

        shm = shared_memory.SharedMemory(create=True, size=max(total, 1))
        try:
            tasks = []
            offset = 0
            for i, s in enumerate(shards):
                shm.buf[offset:offset + len(s)] = s
                tasks.append((shm.name, offset, len(s), step, i))
                offset += len(s)

            results = dict(self._pool.map(_seal_slice, tasks))
            self.last_stats = SealPoolStats("processes", self._workers,
                                            len(shards), total)
            return [results[i] for i in range(len(shards))]
        finally:
            shm.close()
            shm.unlink()

    # -- unsealing ---------------------------------------------------------

    def unseal_all(self, step: int,
                   items: list[tuple[int, bytes]]) -> list[bytes | None]:
        """Verify-and-decrypt a whole commit's shards in parallel.

        `items` is (shard_index, ciphertext) in the order the caller wants
        results, which recovery takes from the manifest rather than
        assuming 0..n-1: the shard index is bound into the nonce and the
        AAD, so it must be the manifest's index and not a position.

        Returns plaintexts positionally, with **None wherever
        authentication failed**. It is the caller's job to refuse; this
        method does not decide policy. Recovery's refusal predicate is
        Algorithm 2's, and it names the shard.

        Why this exists at all: recovery unsealed serially, which on the
        measured a3 rate of 507.9 MiB/s costs about 42 s for a 21 GiB rank
        state while 25 of 26 cores idle, because the AEAD binding holds
        the interpreter lock (see this module's header). Unsealing is the
        same primitive as sealing and parallelises the same way.
        """
        if not items:
            self.last_stats = SealPoolStats("processes" if self._pool
                                            else "serial",
                                            self._workers if self._pool else 1,
                                            0, 0)
            return []

        total = sum(len(c) for _i, c in items)

        if self._pool is None:
            out: list[bytes | None] = []
            for index, c in items:
                try:
                    out.append(self._sealer.unseal(step, index, c))
                except Exception:  # noqa: BLE001
                    out.append(None)
            self.last_stats = SealPoolStats("serial", 1, len(items), total)
            return out

        shm = shared_memory.SharedMemory(create=True, size=max(total, 1))
        try:
            tasks = []
            offsets = []
            offset = 0
            for pos, (index, c) in enumerate(items):
                shm.buf[offset:offset + len(c)] = c
                tasks.append((shm.name, offset, len(c), step, index, pos))
                offsets.append(offset)
                offset += len(c)

            lengths = dict(self._pool.map(_unseal_slice, tasks))
            self.last_stats = SealPoolStats("processes", self._workers,
                                            len(items), total)
            result: list[bytes | None] = []
            for pos in range(len(items)):
                n = lengths[pos]
                if n < 0:
                    result.append(None)
                else:
                    off = offsets[pos]
                    result.append(bytes(shm.buf[off:off + n]))
            return result
        finally:
            shm.close()
            shm.unlink()
