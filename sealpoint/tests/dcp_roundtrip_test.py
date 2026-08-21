"""DCP integration test: seal a real torch state dict, recover it, and
prove a rollback is refused end to end through the DCP path.

Run:  python -m sealpoint.tests.dcp_roundtrip_test

Requires torch (CPU is fine). This is the test that proves storage.py's
composition claim from the paper: DCP writes plaintext into an in-TD
staging directory, SealPoint seals the produced files as shards, and on
recovery DCP performs load-time re-sharding from the unsealed plaintext
without ever knowing sealing happened.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import torch  # noqa: E402

from sealpoint.anchor import LocalFileAnchor  # noqa: E402
from sealpoint.crypto import Sealer  # noqa: E402
from sealpoint.recovery import RollbackRefused  # noqa: E402
from sealpoint.storage import load_sealed, save_sealed  # noqa: E402
from sealpoint.store import LocalDirStore  # noqa: E402

JOB = "job-dcp-roundtrip"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"


def make_state(scale: float) -> dict:
    torch.manual_seed(0)
    return {
        "weights": torch.arange(64, dtype=torch.float32).reshape(8, 8) * scale,
        "moment1": torch.ones(8, 8, dtype=torch.float32) * scale,
        "step": torch.tensor([int(scale * 100)]),
    }


def main() -> int:
    failures = 0
    tmp = tempfile.mkdtemp(prefix="sealpoint-dcp-")
    staging = os.path.join(tmp, "staging")

    def check(name, ok, detail=""):
        nonlocal failures
        if ok:
            print(f"ok   {name}" + (f" ({detail})" if detail else ""))
        else:
            print(f"FAIL {name}: {detail}")
            failures += 1

    try:
        store = LocalDirStore(os.path.join(tmp, "bucket"))
        anchor = LocalFileAnchor(os.path.join(tmp, "ledger.jsonl"), IDENTITY)

        # ---- commit v1 through the real DCP writer ----
        sealer0 = Sealer(K_J, JOB, epoch=0, incarnation=0)
        state_v1 = make_state(1.0)
        res1 = save_sealed(state_v1, sealer0, store, anchor, step=100,
                           staging_root=staging)
        check("DCP save + seal + anchor",
              res1.commit.committed and res1.shard_count > 0,
              f"{res1.shard_count} shards, "
              f"{res1.plaintext_bytes} plaintext bytes")

        # ---- recover into a fresh state dict ----
        target = {
            "weights": torch.zeros(8, 8, dtype=torch.float32),
            "moment1": torch.zeros(8, 8, dtype=torch.float32),
            "step": torch.tensor([0]),
        }
        recovered = load_sealed(target, K_J, JOB, ("w0",), ("att0",),
                                anchor, store, staging_root=staging)
        same = (torch.equal(target["weights"], state_v1["weights"])
                and torch.equal(target["moment1"], state_v1["moment1"])
                and torch.equal(target["step"], state_v1["step"]))
        check("DCP load returns the exact tensors that were sealed", same,
              f"step={recovered.step}, new incarnation="
              f"{recovered.incarnation}")

        # ---- commit v2 in the recovered incarnation ----
        state_v2 = make_state(2.0)
        res2 = save_sealed(state_v2, recovered.new_sealer, store, anchor,
                           step=200, staging_root=staging)
        check("second commit in the recovered incarnation",
              res2.commit.committed)

        # ---- ROLLBACK: operator restores v1's manifest over v2's ----
        v1_manifest = store.get(
            f"{JOB}/manifests/{res1.commit.manifest_digest_hex}.manifest")
        store.put(
            f"{JOB}/manifests/{res2.commit.manifest_digest_hex}.manifest",
            v1_manifest)
        target2 = {
            "weights": torch.zeros(8, 8, dtype=torch.float32),
            "moment1": torch.zeros(8, 8, dtype=torch.float32),
            "step": torch.tensor([0]),
        }
        try:
            load_sealed(target2, K_J, JOB, ("w0",), ("att0",), anchor,
                        store, staging_root=staging)
            check("rollback through the DCP path refused", False,
                  "recovery ACCEPTED a rolled-back checkpoint")
        except RollbackRefused as e:
            check("rollback through the DCP path refused", True, str(e))

        # ---- no plaintext left behind in staging ----
        leftover = []
        if os.path.isdir(staging):
            for root, _d, files in os.walk(staging):
                leftover.extend(os.path.join(root, f) for f in files)
        check("staging directory holds no plaintext after use",
              not leftover,
              f"{len(leftover)} file(s) left" if leftover else "clean")

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'FAILED' if failures else 'PASSED'}: {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
