"""End-to-end smoke test of the SealPoint security core.

Run:  python -m sealpoint.tests.smoke_test    (from the SealPoint/ dir)

Covers, in order:
 1. commit -> recover roundtrip (the honest path)
 2. ROLLBACK REFUSED: the operator restores the previous commit's shards
    and manifest over the latest; recovery must refuse (this is RQ4's
    core scenario in miniature)
 3. shard substitution across commits refused (G2 set-completeness)
 4. modified ciphertext refused (G2 integrity)
 5. missing shard refused (G2 completeness)
 6. cloned-ledger equivocation refused (pinned identity check)
 7. incarnation keys differ across recoveries even at equal (step, shard)
    (the nonce-reuse fix, checked directly on the derived keys)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from sealpoint.anchor import LocalFileAnchor  # noqa: E402
from sealpoint.crypto import Sealer, derive_incarnation_key  # noqa: E402
from sealpoint.pipeline import commit  # noqa: E402
from sealpoint.recovery import RollbackRefused, recover  # noqa: E402
from sealpoint.store import LocalDirStore  # noqa: E402

JOB = "job-sealpoint-smoke"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"


def fresh_env(tmp):
    store = LocalDirStore(os.path.join(tmp, "bucket"))
    anchor = LocalFileAnchor(os.path.join(tmp, "ledger.jsonl"), IDENTITY)
    return store, anchor


def admit(store, anchor):
    return recover(K_J, JOB, ("w0", "w1"), ("att0", "att1"), anchor, store)


def main() -> int:
    failures = 0

    def check(name, fn, expect_refusal=False):
        nonlocal failures
        try:
            fn()
            if expect_refusal:
                print(f"FAIL {name}: expected RollbackRefused, got success")
                failures += 1
            else:
                print(f"ok   {name}")
        except RollbackRefused as e:
            if expect_refusal:
                print(f"ok   {name} (refused: {e})")
            else:
                print(f"FAIL {name}: unexpected refusal: {e}")
                failures += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {name}: {type(e).__name__}: {e}")
            failures += 1

    tmp = tempfile.mkdtemp(prefix="sealpoint-smoke-")
    try:
        store, anchor = fresh_env(tmp)

        # Bootstrap incarnation 0: seal an initial commit at step 100.
        sealer0 = Sealer(K_J, JOB, epoch=0, incarnation=0)
        shards_v1 = [b"weights-shard-0-step100", b"weights-shard-1-step100"]
        r1 = commit(sealer0, store, anchor, step=100, shards=shards_v1,
                    layout={"world_size": 2})
        assert r1.committed

        # 1. honest roundtrip
        def t1():
            st = admit(store, anchor)
            assert st.shards == shards_v1, "recovered plaintext differs"
            assert st.step == 100
        check("roundtrip commit->recover", t1)

        # Continue: the recovered incarnation seals a NEWER commit at 200.
        st = admit(store, anchor)
        shards_v2 = [b"weights-shard-0-step200", b"weights-shard-1-step200"]
        r2 = commit(st.new_sealer, store, anchor, step=200, shards=shards_v2)
        assert r2.committed

        # 2. rollback: operator restores v1 objects over v2's. The anchor
        # still names v2's manifest digest, so recovery must refuse when
        # the fetched manifest does not hash to the anchored digest.
        def t2():
            # simulate restore-old: overwrite v2 manifest object with v1's
            v1_manifest = store.get(f"{JOB}/manifests/"
                                    f"{r1.manifest_digest_hex}.manifest")
            store.put(f"{JOB}/manifests/{r2.manifest_digest_hex}.manifest",
                      v1_manifest)
            admit(store, anchor)
        check("rollback restore-old refused", t2, expect_refusal=True)
        # repair the store for later tests: re-put v2 manifest
        # (recompute from a fresh commit at 200 is not possible -- instead
        # keep a copy strategy: refetch from r2 path is now corrupted, so
        # re-seal step 200 in the CURRENT incarnation and re-anchor)
        st = None

        store2, anchor2 = fresh_env(os.path.join(tmp, "env2"))
        sealerA = Sealer(K_J, JOB, epoch=0, incarnation=0)
        cA = commit(sealerA, store2, anchor2, step=1, shards=[b"s0", b"s1"])
        stA = admit(store2, anchor2)
        cB = commit(stA.new_sealer, store2, anchor2, step=2,
                    shards=[b"s0'", b"s1'"])

        # 3. shard substitution: swap one v2 shard object with v1's shard
        def t3():
            old = store2.get(f"{JOB}/i0/t1/shard0.sealed")
            store2.put(f"{JOB}/i{stA.incarnation}/t2/shard0.sealed", old)
            admit(store2, anchor2)
        check("cross-commit shard substitution refused", t3,
              expect_refusal=True)

        store3, anchor3 = fresh_env(os.path.join(tmp, "env3"))
        s3 = Sealer(K_J, JOB, epoch=0, incarnation=0)
        c3 = commit(s3, store3, anchor3, step=5, shards=[b"a", b"b"])

        # 4. modified ciphertext
        def t4():
            c = store3.get(f"{JOB}/i0/t5/shard1.sealed")
            store3.put(f"{JOB}/i0/t5/shard1.sealed",
                       c[:-1] + bytes([c[-1] ^ 1]))
            admit(store3, anchor3)
        check("modified ciphertext refused", t4, expect_refusal=True)

        store4, anchor4 = fresh_env(os.path.join(tmp, "env4"))
        s4 = Sealer(K_J, JOB, epoch=0, incarnation=0)
        commit(s4, store4, anchor4, step=7, shards=[b"x", b"y"])

        # 5. missing shard
        def t5():
            os.remove(os.path.join(store4.root,
                                   f"{JOB}__i0__t7__shard0.sealed"))
            admit(store4, anchor4)
        check("missing shard refused", t5, expect_refusal=True)

        # 6. cloned ledger with a different identity key: receipts from the
        # clone must fail the pinned-identity check.
        store6, _ = fresh_env(os.path.join(tmp, "env6"))
        s6 = Sealer(K_J, JOB, epoch=0, incarnation=0)
        clone = LocalFileAnchor(os.path.join(tmp, "cloned-ledger.jsonl"),
                                b"WRONG-identity-key-xxxxxxxxxxxxx")
        commit(s6, store6, clone, step=9, shards=[b"p", b"q"])

        def t6():
            # Attack model: the CLONE issues receipts under its own (wrong)
            # identity key; the worker verifies against the PINNED identity
            # baked into its measured image. Appends therefore go to the
            # clone unchanged, while verification uses the pinned key.
            class PinnedVerifierAnchor(LocalFileAnchor):
                def __init__(self, inner):
                    self._inner = inner
                    self._path = inner._path
                    self._key = IDENTITY  # the pinned identity (verify side)

                def append(self, record):
                    return self._inner.append(record)  # clone-signed receipt
            pinned_view = PinnedVerifierAnchor(clone)
            recover(K_J, JOB, ("w0",), ("att0",), pinned_view, store6)
        check("cloned-ledger receipt refused", t6, expect_refusal=True)

        # 7. incarnation keys differ across recoveries at equal (step,shard)
        def t7():
            k_a = derive_incarnation_key(K_J, JOB, 1, 1)
            k_b = derive_incarnation_key(K_J, JOB, 2, 2)
            assert k_a != k_b, "incarnation keys must differ"
            a = Sealer(K_J, JOB, 1, 1).seal(50, 0, b"same-coords")
            b = Sealer(K_J, JOB, 2, 2).seal(50, 0, b"same-coords")
            assert a != b, "same (step,shard) across incarnations must " \
                           "yield different ciphertexts (different keys)"
        check("per-incarnation keys at equal (step,shard)", t7)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'FAILED' if failures else 'PASSED'}: {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
