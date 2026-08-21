"""Pooled unsealing must be indistinguishable from serial unsealing.

Recovery unsealed one shard at a time. On the measured a3 rate of
507.9 MiB/s that is about 42 s for a 21 GiB rank state with 25 of 26 cores
idle, because the AEAD binding holds the interpreter lock (`sealpool`'s
header has the measurement). Unsealing is the same primitive as sealing and
parallelises the same way, so `SealPool.unseal_all` now exists and
`recovery.recover` uses it above a size threshold.

The risk a parallel path introduces is not slowness, it is silence: wrong
shard order, an off-by-one offset into the shared block, or a swallowed
authentication failure would all produce plausible state and only surface as
a corrupt model much later. Two properties are therefore pinned directly.

**Equivalence.** Pooled output is byte-identical to serial output, over
shards of unequal size including an empty one, with a shard count that is
not a multiple of the worker count.

**The refusal predicate survives.** A tampered shard must still refuse
recovery by name. The pool reports a failure as None and never decides
policy, so the named refusal stays in `recovery.recover` where Algorithm 2
puts it.

Run:  python -m pytest sealpoint/tests/unseal_pool_test.py -v
"""

from __future__ import annotations

import os

import pytest

from sealpoint.anchor import LocalFileAnchor
from sealpoint.crypto import Sealer
from sealpoint.pipeline import commit
from sealpoint.recovery import RollbackRefused, recover
from sealpoint.sealpool import SealPool
from sealpoint.store import LocalDirStore

JOB = "job-unseal-pool"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"
STEP = 4242


@pytest.fixture
def sealer():
    return Sealer(K_J, JOB, epoch=3, incarnation=11)


@pytest.fixture
def shards():
    """Unequal sizes, an empty shard, and a count coprime to the workers.

    Every one of those has broken a shared-memory fan-out before: equal
    sizes hide offset arithmetic, an empty payload distinguishes "zero
    bytes" from "failed", and a count that divides evenly hides the tail
    batch.
    """
    return [os.urandom(1024), b"", os.urandom(7), os.urandom(64 * 1024),
            os.urandom(333), os.urandom(1), os.urandom(4096)]


def _sealed(sealer, shards):
    return [sealer.seal(STEP, i, s) for i, s in enumerate(shards)]


class TestEquivalence:
    def test_pooled_unseal_matches_serial_exactly(self, sealer, shards):
        ct = _sealed(sealer, shards)
        items = list(enumerate(ct))
        with SealPool(sealer, workers=4, job_key=K_J) as pool:
            pooled = pool.unseal_all(STEP, items)
            stats = pool.last_stats
        assert stats.strategy == "processes", "the pooled path did not run"
        assert pooled == shards

    def test_manifest_indices_are_used_not_positions(self, sealer):
        """The shard index is bound into the nonce and the AAD, so a pool
        that renumbered shards by position would fail authentication on
        every shard whose manifest index is not its position. Recovery
        takes indices from the manifest, so the pool must too."""
        # Manifest indices that are neither contiguous nor zero-based.
        items = [(idx, sealer.seal(STEP, idx, f"shard-{idx}".encode()))
                 for idx in (2, 5, 9)]
        with SealPool(sealer, workers=3, job_key=K_J) as pool:
            out = pool.unseal_all(STEP, items)
        assert out == [b"shard-2", b"shard-5", b"shard-9"]

    def test_serial_fallback_matches(self, sealer, shards):
        ct = _sealed(sealer, shards)
        no_pool = SealPool(sealer, workers=4, job_key=None)
        out = no_pool.unseal_all(STEP, list(enumerate(ct)))
        assert no_pool.last_stats.strategy == "serial"
        assert out == shards

    def test_empty_input(self, sealer):
        with SealPool(sealer, workers=2, job_key=K_J) as pool:
            assert pool.unseal_all(STEP, []) == []


class TestFailuresAreReportedNotSwallowed:
    def test_one_tampered_shard_yields_none_at_that_position_only(
            self, sealer, shards):
        ct = _sealed(sealer, shards)
        bad = bytearray(ct[3])
        bad[0] ^= 0xFF
        ct[3] = bytes(bad)
        with SealPool(sealer, workers=4, job_key=K_J) as pool:
            out = pool.unseal_all(STEP, list(enumerate(ct)))
        assert out[3] is None
        assert [o for i, o in enumerate(out) if i != 3] == \
               [s for i, s in enumerate(shards) if i != 3]

    def test_wrong_step_fails_every_shard(self, sealer, shards):
        """The AAD binds the step, so unsealing a commit at the wrong step
        must fail wholesale rather than return anything."""
        ct = _sealed(sealer, shards)
        with SealPool(sealer, workers=4, job_key=K_J) as pool:
            out = pool.unseal_all(STEP + 1, list(enumerate(ct)))
        assert all(o is None for o in out)


class TestRecoveryUsesIt:
    """The pooled path must reach recovery, and must not change what
    recovery decides."""

    def _commit(self, tmp_path, payload):
        store = LocalDirStore(str(tmp_path / "bucket"))
        anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"), IDENTITY)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        commit(sealer, store, anchor, step=900, shards=payload)
        return store, anchor

    def test_forced_pool_recovers_the_exact_plaintext(self, tmp_path,
                                                     monkeypatch):
        payload = [b"alpha", b"beta", b"gamma", b""]
        store, anchor = self._commit(tmp_path, payload)

        # Assert the pooled branch was actually taken. Without this the
        # test passes identically if SealPool silently falls back to serial,
        # which is the same trap as a completion marker that does not check
        # the exit code: it would report the new path as exercised when it
        # never ran.
        seen: list[str] = []
        real = SealPool.unseal_all

        def spy(self, step, items):
            out = real(self, step, items)
            seen.append(self.last_stats.strategy)
            return out

        monkeypatch.setattr(SealPool, "unseal_all", spy)
        # Drop the size threshold so a unit-sized state takes the pooled
        # branch. Recovery auto-sizes by total bytes precisely so that the
        # test suite is not paying for process startup on every recovery.
        monkeypatch.setattr("sealpoint.recovery._POOL_MIN_BYTES", 1)
        st = recover(K_J, JOB, ("w0",), ("att0",), anchor, store,
                     unseal_workers=3)
        assert st.shards == payload
        assert st.step == 900
        assert seen == ["processes"], f"pool did not run: {seen}"

    def test_default_threshold_keeps_a_small_state_serial(self, tmp_path,
                                                         monkeypatch):
        """The auto-sizing rule, asserted in the other direction.

        A small recovery must NOT pay for process startup. This is why the
        threshold exists, and it is also why the whole test suite did not
        slow down when the pool arrived."""
        called: list[str] = []
        monkeypatch.setattr(SealPool, "unseal_all",
                            lambda self, s, i: called.append("pool") or [])
        store, anchor = self._commit(tmp_path, [b"alpha", b"beta"])
        st = recover(K_J, JOB, ("w0",), ("att0",), anchor, store)
        assert st.shards == [b"alpha", b"beta"]
        assert called == [], "a tiny state should not spin up a pool"

    def test_pooled_and_serial_recovery_agree(self, tmp_path, monkeypatch):
        payload = [os.urandom(2048), os.urandom(17), b"", os.urandom(999)]
        store, anchor = self._commit(tmp_path, payload)
        serial = recover(K_J, JOB, ("w0",), ("att0",), anchor, store,
                         unseal_workers=1)
        monkeypatch.setattr("sealpoint.recovery._POOL_MIN_BYTES", 1)
        pooled = recover(K_J, JOB, ("w0",), ("att0",), anchor, store,
                         unseal_workers=4)
        assert serial.shards == pooled.shards == payload

    def test_pooled_path_refuses_by_name_on_auth_failure(self, monkeypatch):
        """The refusal predicate itself, isolated from the checks that run
        before it.

        Reaching authenticated decryption through `recover` with a
        digest-consistent forgery would require re-anchoring a rebuilt
        manifest, which is a different attack and one the adversarial
        harness already covers. What this change could plausibly break is
        narrower: whether a None from the pool still becomes a refusal that
        names the shard. So this calls the helper directly.
        """
        from sealpoint.manifest import ShardEntry
        from sealpoint.recovery import _unseal_all

        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        payload = [b"alpha", b"beta", b"gamma"]
        ct = [sealer.seal(900, i, p) for i, p in enumerate(payload)]
        forged = bytearray(ct[1])
        forged[0] ^= 0xFF
        ct[1] = bytes(forged)
        entries = [ShardEntry(name=f"shard{i}.sealed", index=i, size=len(p),
                              digest_hex="00" * 32)
                   for i, p in enumerate(payload)]

        monkeypatch.setattr("sealpoint.recovery._POOL_MIN_BYTES", 1)
        with pytest.raises(RollbackRefused, match="shard1.sealed"):
            _unseal_all(sealer, K_J, 900, entries, ct, 3)

        # And the serial path names the same shard, so the two paths are
        # not merely both refusing, they are refusing identically.
        with pytest.raises(RollbackRefused, match="shard1.sealed"):
            _unseal_all(sealer, K_J, 900, entries, ct, 1)

    def test_pooled_path_does_not_bypass_the_digest_check(self, tmp_path,
                                                         monkeypatch):
        """A tampered sealed object must still refuse before unsealing.

        The digest check runs ahead of decryption, and this asserts the
        single-pass rewrite of it did not weaken it on the pooled path.
        """
        payload = [b"alpha", b"beta", b"gamma"]
        store, anchor = self._commit(tmp_path, payload)
        names = sorted(n for n in os.listdir(store.root)
                       if "shard" in n or n.endswith(".sealed"))
        assert names, f"no sealed shards found in {os.listdir(store.root)}"
        path = os.path.join(store.root, names[0])
        with open(path, "rb") as f:
            raw = bytearray(f.read())
        raw[0] ^= 0xFF
        with open(path, "wb") as f:
            f.write(bytes(raw))

        monkeypatch.setattr("sealpoint.recovery._POOL_MIN_BYTES", 1)
        with pytest.raises(RollbackRefused, match="digest mismatch"):
            recover(K_J, JOB, ("w0",), ("att0",), anchor, store,
                    unseal_workers=3)
