"""SealPool: parallel sealing must be byte-identical to serial sealing.

The whole point of the pool is throughput, so the risk it introduces is
that a parallel path quietly produces DIFFERENT ciphertexts -- wrong
nonces, wrong shard order, a worker with stale key material. Those would
not fail loudly; they would fail at recovery, months later. This test
pins equivalence directly.

Run:  python -m sealpoint.tests.sealpool_test
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from sealpoint.anchor import LocalFileAnchor  # noqa: E402
from sealpoint.crypto import Sealer  # noqa: E402
from sealpoint.pipeline import commit  # noqa: E402
from sealpoint.recovery import recover  # noqa: E402
from sealpoint.sealpool import SealPool  # noqa: E402
from sealpoint.store import LocalDirStore  # noqa: E402

JOB = "job-sealpool"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"


def main() -> int:
    failures = 0

    def check(name, ok, detail=""):
        nonlocal failures
        if ok:
            print(f"ok   {name}" + (f" ({detail})" if detail else ""))
        else:
            print(f"FAIL {name}: {detail}")
            failures += 1

    tmp = tempfile.mkdtemp(prefix="sealpoint-pool-")
    try:
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        shards = [os.urandom(64 * 1024) for _ in range(9)]  # odd count

        serial = [sealer.seal(500, i, s) for i, s in enumerate(shards)]

        with SealPool(sealer, workers=4, job_key=K_J) as pool:
            parallel = pool.seal_all(500, shards)
            stats = pool.last_stats

        check("pool sealed via worker processes",
              stats is not None and stats.strategy == "processes",
              f"strategy={stats.strategy if stats else '?'}, "
              f"workers={stats.workers if stats else '?'}")
        check("parallel ciphertexts are byte-identical to serial",
              parallel == serial,
              f"{sum(a == b for a, b in zip(parallel, serial))}/"
              f"{len(shards)} shards match")
        check("shard order preserved",
              all(sealer.unseal(500, i, c) == shards[i]
                  for i, c in enumerate(parallel)),
              "every shard unseals at its own index")

        # Serial fallback must produce the same bytes too.
        no_pool = SealPool(sealer, workers=4, job_key=None)
        fallback = no_pool.seal_all(500, shards)
        check("serial fallback matches",
              fallback == serial
              and no_pool.last_stats.strategy == "serial")

        # End to end: a pool-sealed commit must recover cleanly.
        store = LocalDirStore(os.path.join(tmp, "bucket"))
        anchor = LocalFileAnchor(os.path.join(tmp, "ledger.jsonl"), IDENTITY)
        with SealPool(sealer, workers=4, job_key=K_J) as pool:
            res = commit(sealer, store, anchor, step=700,
                         shards=[b"alpha", b"beta", b"gamma"],
                         seal_pool=pool)
        st = recover(K_J, JOB, ("w0",), ("att0",), anchor, store)
        check("pool-sealed commit recovers to the exact plaintext",
              res.committed and st.shards == [b"alpha", b"beta", b"gamma"],
              f"step={st.step}")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'FAILED' if failures else 'PASSED'}: {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
