#!/usr/bin/env python3
"""Where do the 45 s before the first object land actually go?

rq1h's sealed phase two was 213.3 s at 18.07 GiB, of which about 163 s was
upload, leaving 49.9 s in front. That implies sealing and digesting at about
371 MiB/s across 24 worker processes, against roughly 500 MiB/s single threaded.
A 24-way pool that cannot beat one core is not spending its time on
cryptography, and this separates the candidates instead of guessing.

Four measurements over the same shards, all CPU only, no GPU and no network:

  1 serial   one shard sealed in this process          -> single-core AEAD rate
  2 copy     filling a SharedMemory block              -> the copy-in cost
  3 pool_A   SealPool.seal_all, the production path    -> workers RETURN bytes
  4 pool_B   same pool, workers return only a LENGTH   -> ciphertext stays in shm

3 against 4 is the decisive pair. `_seal_slice` returns each ciphertext through
the pool's pipe, so the whole state is pickled back to the parent. `_unseal_slice`
already refuses to do this: it decrypts IN PLACE and returns a length, and its
docstring explains why. Sealing cannot be quite that cheap because a ciphertext
is 16 bytes longer than its plaintext and does not fit the slot, but an output
block with 16 bytes of slack per shard would do the same job. If pool_B is much
faster than pool_A, that fix is worth writing; if not, it is not.

Usage: seal_pool_cost.py OUT.json [N_SHARDS] [SHARD_MIB]

Defaults to 8 shards of 1024 MiB, which is 8 GiB and matches the production
chunk size. A small SHARD_MIB is for smoke-testing the script itself, not for
measuring anything: the pipe cost this exists to find scales with the bytes.
"""
from __future__ import annotations

import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import shared_memory

sys.path.insert(0, os.path.expanduser("~"))

from sealpoint.crypto import Sealer                      # noqa: E402
from sealpoint.keyrelease import bench_job_key           # noqa: E402
from sealpoint.sealpool import SealPool, _init_worker    # noqa: E402

MIB = 1024 ** 2
GIB = 1024 ** 3
TAG = 16

_W: dict = {}


def _init_b(job_key: bytes, job_id: str, epoch: int, incarnation: int,
            bare: bool) -> None:
    """Same worker state as the production initializer."""
    _init_worker(job_key, job_id, epoch, incarnation, bare)
    from sealpoint import sealpool
    _W["sealer"] = sealpool._W["sealer"]


def _seal_slice_inplace(task) -> tuple[int, int]:
    """Variant B: seal out of the input block, write the ciphertext into the
    output block, return only its length. The mirror of _unseal_slice."""
    in_name, out_name, offset, length, out_offset, step, index = task
    src = shared_memory.SharedMemory(name=in_name)
    dst = shared_memory.SharedMemory(name=out_name)
    try:
        plaintext = bytes(src.buf[offset:offset + length])
        ct = _W["sealer"].seal(step, index, plaintext)
        dst.buf[out_offset:out_offset + len(ct)] = ct
        return index, len(ct)
    finally:
        src.close()
        dst.close()


def _payload(nbytes: int) -> bytes:
    block = os.urandom(64 * MIB)
    reps, rest = divmod(nbytes, len(block))
    return block * reps + block[:rest]


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else "seal_pool_cost.json"
    n_shards = int(sys.argv[2]) if len(sys.argv) > 2 else 8
    shard_mib = int(sys.argv[3]) if len(sys.argv) > 3 else 1024
    shard_bytes = shard_mib * MIB
    if os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 2

    job_id = "sealpool-cost-probe"
    key = bench_job_key(job_id)
    sealer = Sealer(key, job_id, 0, 0)
    workers = max(1, (os.cpu_count() or 2) - 2)

    print(f"building {n_shards} shards of {shard_mib} MiB", flush=True)
    shards = [_payload(shard_bytes) for _ in range(n_shards)]
    total = sum(len(s) for s in shards)
    res: dict = {"shards": len(shards), "shard_bytes": shard_bytes,
                 "total_bytes": total, "workers": workers,
                 "cpu_count": os.cpu_count()}

    # 1: single-core AEAD rate, one shard.
    t0 = time.perf_counter()
    sealer.seal(0, 0, shards[0])
    dt = time.perf_counter() - t0
    res["serial_one_shard"] = {"seconds": dt,
                               "mib_per_s": shard_bytes / MIB / dt}
    print("  serial one shard: {:.1f} MiB/s".format(
        res["serial_one_shard"]["mib_per_s"]), flush=True)

    # 2: the copy into shared memory, which both variants pay.
    shm = shared_memory.SharedMemory(create=True, size=total)
    try:
        t0 = time.perf_counter()
        off = 0
        for s in shards:
            shm.buf[off:off + len(s)] = s
            off += len(s)
        dt = time.perf_counter() - t0
        res["copy_into_shm"] = {"seconds": dt, "mib_per_s": total / MIB / dt}
        print("  copy into shm: {:.1f} MiB/s".format(
            res["copy_into_shm"]["mib_per_s"]), flush=True)
    finally:
        shm.close()
        shm.unlink()

    # 3: the production path, end to end.
    pool = SealPool(sealer, workers=workers, job_key=key)
    pool.start()
    try:
        t0 = time.perf_counter()
        cts = pool.seal_all(1, shards)
        dt = time.perf_counter() - t0
        res["pool_A_return_bytes"] = {
            "seconds": dt, "mib_per_s": total / MIB / dt,
            "ciphertext_bytes": sum(len(c) for c in cts)}
        print("  pool A, workers return bytes: {:.1f} MiB/s in {:.1f} s".format(
            res["pool_A_return_bytes"]["mib_per_s"], dt), flush=True)
        del cts
    finally:
        pool.close()

    # 4: the same work with the ciphertext left in shared memory.
    poolb = ProcessPoolExecutor(
        max_workers=workers, initializer=_init_b,
        initargs=(key, job_id, 0, 0, False))
    src = shared_memory.SharedMemory(create=True, size=total)
    dst = shared_memory.SharedMemory(create=True,
                                     size=total + TAG * len(shards))
    try:
        t0 = time.perf_counter()
        tasks = []
        off = out_off = 0
        for i, s in enumerate(shards):
            src.buf[off:off + len(s)] = s
            tasks.append((src.name, dst.name, off, len(s), out_off, 1, i))
            off += len(s)
            out_off += len(s) + TAG
        lens = dict(poolb.map(_seal_slice_inplace, tasks))
        dt = time.perf_counter() - t0
        res["pool_B_return_length"] = {
            "seconds": dt, "mib_per_s": total / MIB / dt,
            "ciphertext_bytes": sum(lens.values())}
        print("  pool B, ciphertext stays in shm: {:.1f} MiB/s in {:.1f} s"
              .format(res["pool_B_return_length"]["mib_per_s"], dt), flush=True)
    finally:
        poolb.shutdown(wait=True)
        src.close(); src.unlink()
        dst.close(); dst.unlink()

    a = res["pool_A_return_bytes"]["seconds"]
    b = res["pool_B_return_length"]["seconds"]
    res["speedup_B_over_A"] = a / b if b else None
    res["_interpretation"] = (
        "pool_A is the production path. pool_B differs from it in exactly one "
        "respect: the ciphertext is written into a shared output block rather "
        "than returned through the pool's pipe. A large speedup therefore "
        "attributes the gap to the return path and not to the AEAD. Compare "
        "both against serial_one_shard scaled by the worker count to see how "
        "much of the pool's theoretical parallelism is being realised."
    )
    res["_context"] = {
        "rq1h_phase_two_s": 213.3,
        "rq1h_upload_s_measured": 163.4,
        "rq1h_pre_upload_s": 49.9,
        "rq1h_state_gib": 18.073,
        "implied_pre_upload_mib_per_s": 371.0,
    }
    with open(out_path, "w") as fh:
        json.dump(res, fh, indent=1, sort_keys=True)
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
