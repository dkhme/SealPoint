"""Probe: can phase-two sealing be parallelized at all on this stack?

Threads do not scale (cryptography 49's Rust/pyo3 backend holds the GIL
across AEAD calls; see docs/notes.md). This probe measures the remedies:
worker PROCESSES with shared memory (so the 21 GB never gets pickled),
against a single-threaded floor and a SHA-256 control that is known to
release the GIL.

Run:  python scripts/probe_seal_parallelism.py
"""

from __future__ import annotations

import hashlib
import os
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import shared_memory

from cryptography.hazmat.primitives.ciphers.aead import AESGCMSIV

KEY = bytes(range(32))
SHARD_MIB = 4
N_SHARDS = 16


def _seal_from_shm(args):
    """Runs in a worker PROCESS. Reads its slice out of shared memory, so
    the plaintext is never pickled across the process boundary."""
    shm_name, offset, length, index = args
    shm = shared_memory.SharedMemory(name=shm_name)
    try:
        data = bytes(shm.buf[offset:offset + length])
        aead = AESGCMSIV(KEY)
        return len(aead.encrypt(index.to_bytes(12, "big"), data, None))
    finally:
        shm.close()


def main() -> None:
    size = SHARD_MIB * 1024 * 1024
    total_mib = SHARD_MIB * N_SHARDS
    payload = os.urandom(size * N_SHARDS)

    aead = AESGCMSIV(KEY)
    nonces = [i.to_bytes(12, "big") for i in range(N_SHARDS)]
    shards = [payload[i * size:(i + 1) * size] for i in range(N_SHARDS)]

    def rate(seconds: float) -> str:
        return f"{total_mib / seconds:8.1f} MiB/s"

    print(f"payload {total_mib} MiB in {N_SHARDS} shards, "
          f"{os.cpu_count()} logical CPUs\n")

    # --- floor: single-threaded ---
    t0 = time.perf_counter()
    for n, s in zip(nonces, shards):
        aead.encrypt(n, s, None)
    single = time.perf_counter() - t0
    print(f"seal, 1 thread            {single*1000:8.1f} ms  {rate(single)}"
          f"  speedup 1.00x")

    # --- threads (expected: no scaling) ---
    for w in (4, 8):
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=w) as ex:
            list(ex.map(lambda a: aead.encrypt(a[0], a[1], None),
                        zip(nonces, shards)))
        d = time.perf_counter() - t0
        print(f"seal, {w:2d} threads          {d*1000:8.1f} ms  {rate(d)}"
              f"  speedup {single/d:.2f}x")

    # --- processes over shared memory (the candidate remedy) ---
    # Measured two ways, because they answer different questions. COLD
    # includes pool startup, which on Windows spawns and re-imports per
    # worker; that cost is paid once per training job, not once per
    # commit, so it must not be charged to the steady-state rate. WARM
    # reuses the pool across rounds and is the number that matters for a
    # job committing every few minutes for days.
    shm = shared_memory.SharedMemory(create=True, size=len(payload))
    try:
        shm.buf[:len(payload)] = payload
        args = [(shm.name, i * size, size, i) for i in range(N_SHARDS)]
        for w in (4, 8):
            t0 = time.perf_counter()
            with ProcessPoolExecutor(max_workers=w) as ex:
                list(ex.map(_seal_from_shm, args))
            cold = time.perf_counter() - t0
            print(f"seal, {w:2d} processes COLD   {cold*1000:8.1f} ms  "
                  f"{rate(cold)}  speedup {single/cold:.2f}x  "
                  f"(includes pool startup)")

        for w in (4, 8):
            with ProcessPoolExecutor(max_workers=w) as ex:
                list(ex.map(_seal_from_shm, args))   # warm the workers
                best = None
                for _ in range(3):
                    t0 = time.perf_counter()
                    list(ex.map(_seal_from_shm, args))
                    d = time.perf_counter() - t0
                    best = d if best is None else min(best, d)
            print(f"seal, {w:2d} processes WARM   {best*1000:8.1f} ms  "
                  f"{rate(best)}  speedup {single/best:.2f}x  "
                  f"(steady state, pool reused)")
    finally:
        shm.close()
        shm.unlink()

    # --- control: SHA-256 does release the GIL ---
    t0 = time.perf_counter()
    for s in shards:
        hashlib.sha256(s).digest()
    h1 = time.perf_counter() - t0
    with ThreadPoolExecutor(max_workers=8) as ex:
        t0 = time.perf_counter()
        list(ex.map(lambda b: hashlib.sha256(b).digest(), shards))
        h8 = time.perf_counter() - t0
    print(f"\ncontrol: sha256 1 thread  {h1*1000:8.1f} ms")
    print(f"control: sha256 8 threads {h8*1000:8.1f} ms  "
          f"speedup {h1/h8:.2f}x  (proves the pool and the machine "
          f"can scale)")


if __name__ == "__main__":
    main()
