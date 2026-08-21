"""Chunking a DCP file into sub-limit shards must be invisible and exact.

One AEAD invocation accepts at most `crypto.AEAD_MAX_SHARD_BYTES`, which is
2 GiB, and DCP writes one file per rank. Sealing each file whole therefore
put a hard 2 GiB ceiling on a system whose target configuration is 21 GiB per
rank: that configuration could not commit at all. `storage` now splits each
file into chunks of at most `DEFAULT_CHUNK_BYTES` and seals each chunk as its
own shard (docs/decisions/SHARD-CHUNKING.md).

The risk chunking introduces is not failure, it is a plausible-looking
reassembly. Three properties are therefore pinned directly.

**Exactness.** A file reassembles to the same bytes it was split from, for a
size that is not a multiple of the chunk size, for one that is, and for a file
smaller than one chunk. The short final chunk is where an off-by-one lives.

**Index uniqueness.** Shard indices stay globally unique and contiguous within
a commit. This is the one property here that is a SECURITY property: the nonce
is (step, shard_index), so a repeated index under one incarnation key is a
nonce reuse rather than a bookkeeping slip.

**Refusals are named.** A layout that does not describe its own shard set, and
a shard too large for one AEAD invocation, both refuse with a message naming
what is wrong. The oversize case is tested by lowering the constant rather
than allocating 2 GiB.

Run:  python -m pytest sealpoint/tests/chunked_shard_test.py -v
"""

from __future__ import annotations

import os

import pytest

from sealpoint import crypto, storage
from sealpoint.anchor import LocalFileAnchor
from sealpoint.crypto import Sealer, ShardTooLarge
from sealpoint.pipeline import commit
from sealpoint.storage import _plan_chunks, _read_chunks, _restore_files
from sealpoint.store import LocalDirStore

JOB = "job-chunked"
K_J = bytes(range(32))
IDENTITY = b"pinned-ledger-identity-key-00000"


def _write(directory: str, rel: str, payload: bytes) -> None:
    path = os.path.join(directory, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(payload)


def _files(directory: str, spec: dict[str, bytes]) -> list[str]:
    for rel, payload in spec.items():
        _write(directory, rel, payload)
    return storage._ordered_shard_files(directory)


# --------------------------------------------------------------------------
# The plan: index ranges, and the short final chunk
# --------------------------------------------------------------------------


class TestChunkPlan:

    def test_short_final_chunk(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"x" * 2500})
        plan = _plan_chunks(d, names, 1000)
        assert plan == [{"name": "a.bin", "bytes": 2500, "first_index": 0,
                         "chunks": 3}]
        shards = _read_chunks(d, plan, 1000)
        assert [len(s) for s in shards] == [1000, 1000, 500]
        assert b"".join(shards) == b"x" * 2500

    def test_exact_multiple_produces_no_empty_trailing_chunk(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"y" * 3000})
        plan = _plan_chunks(d, names, 1000)
        assert plan[0]["chunks"] == 3
        shards = _read_chunks(d, plan, 1000)
        assert [len(s) for s in shards] == [1000, 1000, 1000]

    def test_file_smaller_than_a_chunk_is_one_shard(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"z" * 10})
        plan = _plan_chunks(d, names, 1 << 20)
        assert plan[0]["chunks"] == 1
        assert _read_chunks(d, plan, 1 << 20) == [b"z" * 10]

    def test_zero_length_file_gets_exactly_one_empty_shard(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"empty.bin": b"", "a.bin": b"q" * 5})
        plan = _plan_chunks(d, names, 1000)
        assert [(r["name"], r["chunks"]) for r in plan] == [
            ("a.bin", 1), ("empty.bin", 1)]
        shards = _read_chunks(d, plan, 1000)
        assert shards == [b"q" * 5, b""]

    def test_indices_are_unique_and_contiguous_across_files(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"a" * 2500, "b.bin": b"b" * 999,
                           "sub/c.bin": b"c" * 4001})
        plan = _plan_chunks(d, names, 1000)
        seen: list[int] = []
        for rec in plan:
            seen.extend(range(rec["first_index"],
                              rec["first_index"] + rec["chunks"]))
        assert sorted(seen) == list(range(len(seen)))
        assert len(set(seen)) == len(seen)
        assert len(_read_chunks(d, plan, 1000)) == len(seen)

    def test_ordering_is_the_sorted_file_order(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"b.bin": b"B", "a.bin": b"A", "sub/a.bin": b"S"})
        plan = _plan_chunks(d, names, 1000)
        assert [r["name"] for r in plan] == names == sorted(names)

    def test_a_chunk_size_above_the_aead_limit_is_refused(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"a"})
        with pytest.raises(ValueError, match="exceeds the"):
            _plan_chunks(d, names, crypto.AEAD_MAX_SHARD_BYTES + 1)

    def test_a_file_that_grew_after_planning_is_refused(self, tmp_path):
        d = str(tmp_path)
        names = _files(d, {"a.bin": b"a" * 1500})
        plan = _plan_chunks(d, names, 1000)
        _write(d, "a.bin", b"a" * 4000)         # changed under us
        with pytest.raises(RuntimeError, match="changed after the plan"):
            _read_chunks(d, plan, 1000)


# --------------------------------------------------------------------------
# Reassembly
# --------------------------------------------------------------------------


class TestReassembly:

    def test_round_trip_is_byte_exact(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        spec = {"a.bin": os.urandom(2500), "b.bin": b"",
                "sub/c.bin": os.urandom(1001)}
        names = _files(src, spec)
        plan = _plan_chunks(src, names, 700)
        shards = _read_chunks(src, plan, 700)

        _restore_files(dst, shards, plan)
        for rel, payload in spec.items():
            with open(os.path.join(dst, rel), "rb") as f:
                assert f.read() == payload

    def test_a_missing_chunk_refuses_and_names_the_file(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        names = _files(src, {"weights.bin": b"w" * 2500})
        plan = _plan_chunks(src, names, 1000)
        shards = _read_chunks(src, plan, 1000)

        with pytest.raises(RuntimeError) as e:
            _restore_files(dst, shards[:-1], plan)      # last chunk gone
        assert "weights.bin" in str(e.value)
        assert "shard 2" in str(e.value)

    def test_a_wrong_recorded_length_refuses(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        names = _files(src, {"a.bin": b"a" * 2500})
        plan = _plan_chunks(src, names, 1000)
        shards = _read_chunks(src, plan, 1000)
        plan[0]["bytes"] = 2499

        with pytest.raises(RuntimeError, match="reassembled to 2500 bytes"):
            _restore_files(dst, shards, plan)

    def test_a_non_contiguous_layout_refuses(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        names = _files(src, {"a.bin": b"a" * 1000, "b.bin": b"b" * 1000})
        plan = _plan_chunks(src, names, 1000)
        shards = _read_chunks(src, plan, 1000)
        plan[1]["first_index"] = 0                      # overlaps a.bin

        with pytest.raises(RuntimeError, match="contiguous"):
            _restore_files(dst, shards, plan)

    def test_a_reordered_chunk_refuses_when_the_chunk_size_is_known(
            self, tmp_path):
        """The one gap the recorded length does not close.

        A writer that emitted a file's chunks short-first would reassemble to
        the right length and the wrong bytes. Passing `chunk_bytes` catches
        it. An adversary cannot reach this: the AAD binds the shard index, so
        a chunk at the wrong index fails decryption first. This is a
        defence against a future writer bug.
        """
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        names = _files(src, {"a.bin": b"a" * 1000 + b"b" * 500})
        plan = _plan_chunks(src, names, 1000)
        shards = _read_chunks(src, plan, 1000)
        reordered = [shards[1], shards[0]]              # short chunk first

        # Without the chunk size, the length still checks out: 1500 either
        # way. This is the case that motivates recording it.
        _restore_files(dst, reordered, plan)
        with open(os.path.join(dst, "a.bin"), "rb") as f:
            assert f.read() != b"a" * 1000 + b"b" * 500

        with pytest.raises(RuntimeError, match="must be the recorded chunk"):
            _restore_files(dst, reordered, plan, 1000)

    def test_a_final_chunk_above_the_chunk_size_refuses(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        # Planned as one chunk, then read back against a smaller recorded
        # chunk size: the only shape in which the final chunk is the first
        # thing found to be too big.
        names = _files(src, {"a.bin": b"a" * 1500})
        plan = _plan_chunks(src, names, 2000)
        shards = _read_chunks(src, plan, 2000)
        assert len(shards) == 1

        with pytest.raises(RuntimeError, match="above the recorded chunk"):
            _restore_files(dst, shards, plan, 1000)

    def test_an_unaccounted_shard_refuses(self, tmp_path):
        src, dst = str(tmp_path / "src"), str(tmp_path / "dst")
        os.makedirs(dst, exist_ok=True)
        names = _files(src, {"a.bin": b"a" * 1000})
        plan = _plan_chunks(src, names, 1000)
        shards = _read_chunks(src, plan, 1000)

        with pytest.raises(RuntimeError, match="accounts for 1 shard"):
            _restore_files(dst, shards + [b"extra"], plan)


# --------------------------------------------------------------------------
# The size refusal, tested by lowering the constant
# --------------------------------------------------------------------------


class TestOversizeRefusal:

    def test_seal_refuses_by_name(self, monkeypatch):
        monkeypatch.setattr(crypto, "AEAD_MAX_SHARD_BYTES", 64)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        with pytest.raises(ShardTooLarge, match="shard 3 at step 7"):
            sealer.seal(7, 3, b"p" * 65)
        assert len(sealer.seal(7, 3, b"p" * 64)) == 64 + 16

    def test_unseal_refuses_by_name(self, monkeypatch):
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        c = sealer.seal(7, 3, b"p" * 64)
        monkeypatch.setattr(crypto, "AEAD_MAX_SHARD_BYTES", 64)
        with pytest.raises(ShardTooLarge, match="ciphertext bytes"):
            sealer.unseal(7, 3, c)               # 80 ciphertext bytes

    def test_commit_refuses_before_uploading_anything(self, tmp_path,
                                                     monkeypatch):
        monkeypatch.setattr(crypto, "AEAD_MAX_SHARD_BYTES", 64)
        store = LocalDirStore(str(tmp_path / "bucket"))
        anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"), IDENTITY)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)

        with pytest.raises(ShardTooLarge, match="chunk it before sealing"):
            commit(sealer, store, anchor, step=1,
                   shards=[b"a" * 10, b"b" * 65])
        # Nothing was uploaded: the refusal happens before the first shard is
        # sealed, so there is no debris to reason about. The undersized shard
        # at index 0 would otherwise already be in the store.
        with pytest.raises(KeyError):
            store.get(f"{JOB}/i0/t1/shard0.sealed")


# --------------------------------------------------------------------------
# The defect and the fix, side by side
# --------------------------------------------------------------------------


class TestTheDefectAndTheFix:
    """The whole point, at 1/2600 scale.

    The AEAD limit is lowered to 8 KiB and a 20 KB file stands in for a
    21 GiB per-rank state. Sealing that file whole, which is exactly what
    phase two did before chunking, refuses; splitting it commits and
    reassembles. Scaling the limit down rather than the state up is what
    makes this runnable in a test at all, and the arithmetic is the same
    either way: one shard cannot exceed one AEAD invocation.
    """

    def test_whole_file_refuses_where_chunks_commit(self, tmp_path,
                                                    monkeypatch):
        monkeypatch.setattr(crypto, "AEAD_MAX_SHARD_BYTES", 8192)
        src = str(tmp_path / "src")
        payload = os.urandom(20000)
        names = _files(src, {"rank0.distcp": payload})
        store = LocalDirStore(str(tmp_path / "bucket"))
        anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"), IDENTITY)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)

        # What phase two used to do: one file, one shard.
        with pytest.raises(ShardTooLarge, match="20000"):
            commit(sealer, store, anchor, step=100, shards=[payload])

        # What it does now.
        plan = _plan_chunks(src, names, 8192)
        shards = _read_chunks(src, plan, 8192)
        assert len(shards) == 3
        res = commit(sealer, store, anchor, step=100, shards=shards,
                     layout={"dcp_files": names,
                             "world_size_at_save": len(names),
                             "chunk_bytes": 8192, "file_chunks": plan})
        assert res.committed

        # And the bytes survive the round trip, unsealed under the manifest's
        # own coordinates.
        dst = str(tmp_path / "dst")
        os.makedirs(dst)
        _restore_files(dst, shards, plan)
        with open(os.path.join(dst, "rank0.distcp"), "rb") as f:
            assert f.read() == payload


# --------------------------------------------------------------------------
# End to end through the real DCP writer
# --------------------------------------------------------------------------

# Skipped rather than importorskip'd at module level: everything above this
# line is deliberately torch-free, and a module-level skip would hide all of
# it on a machine without torch.
try:
    import torch
except ImportError:                                      # pragma: no cover
    torch = None

needs_torch = pytest.mark.skipif(torch is None,
                                 reason="DCP round trip needs torch")


def _state(scale: float) -> dict:
    return {
        "weights": torch.arange(64 * 64, dtype=torch.float32).reshape(64, 64)
        * scale,
        "moment1": torch.ones(64, 64, dtype=torch.float32) * scale,
        "step": torch.tensor([int(scale * 100)]),
    }


def _zeros() -> dict:
    return {
        "weights": torch.zeros(64, 64, dtype=torch.float32),
        "moment1": torch.zeros(64, 64, dtype=torch.float32),
        "step": torch.tensor([0]),
    }


@needs_torch
class TestDcpRoundTripChunked:
    """The validation the decision doc calls for: lower the chunk size on a
    small state rather than raise the state size past 2 GiB."""

    def _commit_and_recover(self, tmp_path, chunk_bytes):
        from sealpoint.storage import load_sealed, save_sealed

        store = LocalDirStore(str(tmp_path / "bucket"))
        anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"), IDENTITY)
        staging = str(tmp_path / "staging")
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)

        src = _state(1.0)
        res = save_sealed(src, sealer, store, anchor, step=100,
                          staging_root=staging, chunk_bytes=chunk_bytes)
        target = _zeros()
        rec = load_sealed(target, K_J, JOB, ("w0",), ("att0",), anchor, store,
                          staging_root=staging)
        return res, rec, src, target, store

    def test_chunked_commit_recovers_the_exact_tensors(self, tmp_path):
        res, rec, src, target, _store = self._commit_and_recover(
            tmp_path, chunk_bytes=4096)

        # 64x64 fp32 is 16 KiB per tensor, so a 4 KiB chunk must split.
        assert res.shard_count > 2, res.shard_count
        assert torch.equal(target["weights"], src["weights"])
        assert torch.equal(target["moment1"], src["moment1"])
        assert torch.equal(target["step"], src["step"])
        assert rec.step == 100

    def test_the_chunked_layout_is_recorded_and_indices_are_unique(
            self, tmp_path):
        from sealpoint.manifest import Manifest

        res, _rec, _src, _target, store = self._commit_and_recover(
            tmp_path, chunk_bytes=4096)
        raw = store.get(
            f"{JOB}/manifests/{res.commit.manifest_digest_hex}.manifest")
        m = Manifest.from_canonical_bytes(raw)

        plan = m.layout["file_chunks"]
        assert m.layout["chunk_bytes"] == 4096
        assert sum(r["chunks"] for r in plan) == len(m.shards)
        # world_size_at_save still counts FILES, not shards.
        assert m.layout["world_size_at_save"] == len(plan)
        assert m.layout["world_size_at_save"] < len(m.shards)

        indices = [s.index for s in m.shards]
        assert sorted(indices) == list(range(len(indices)))

    def test_an_unchunked_commit_records_no_chunk_layout(self, tmp_path):
        """Backwards compatibility: a state small enough to need no chunking
        must produce exactly the layout this code produced before chunking
        existed, so every manifest and every measurement already recorded
        stays reproducible."""
        from sealpoint.manifest import Manifest

        res, _rec, _src, target, store = self._commit_and_recover(
            tmp_path, chunk_bytes=None)
        raw = store.get(
            f"{JOB}/manifests/{res.commit.manifest_digest_hex}.manifest")
        m = Manifest.from_canonical_bytes(raw)

        assert set(m.layout) == {"dcp_files", "world_size_at_save"}
        assert m.layout["world_size_at_save"] == len(m.shards)
        assert torch.equal(target["weights"], _state(1.0)["weights"])
