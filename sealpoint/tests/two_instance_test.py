"""Two-instance (multi-rank) commit tests.

Two layers:

1. Single-process logic tests exercise the aggregation directly: two ranks
   seal disjoint global index ranges, rank 0 folds both fragments into ONE
   manifest with ONE anchor append, and recovery reconstructs the whole
   cross-rank set. These are deterministic and always run.

2. A genuine two-process gloo test spawns rank 0 and rank 1 as separate OS
   processes with a real torch.distributed rendezvous, so the coordination
   (rendezvous, fragment exchange, single append, cross-rank recover) runs
   the way the two-VM driver runs it, minus the second trust domain (both
   processes share this host, so instance-identity gates are validated on the
   real instances, not here).
"""

from __future__ import annotations

import hashlib
import json
import os

import pytest

from .. import pipeline
from ..anchor import LocalFileAnchor
from ..crypto import Sealer
from ..manifest import Manifest
from ..recovery import RollbackRefused, recover
from ..store import LocalDirStore

_JOB_KEY = hashlib.sha256(b"two-instance-test-job-key").digest()
_ID_KEY = b"x" * 32


def _mk(tmp_path):
    store = LocalDirStore(os.path.join(str(tmp_path), "store"))
    anchor = LocalFileAnchor(os.path.join(str(tmp_path), "ledger"), _ID_KEY)
    return store, anchor


def _rank_shards(rank, n, size=1024):
    return [(f"r{rank}s{i}".encode() * (size // 8 + 1))[:size] for i in range(n)]


def _n_commit_records(ledger_path):
    with open(ledger_path) as f:
        lines = [json.loads(x) for x in f.read().splitlines() if x]
    return sum(1 for L in lines if L["record"]["type"] == "commit")


# --- layer 1: single-process aggregation logic --------------------------------

def test_two_ranks_one_manifest_one_append(tmp_path):
    store, anchor = _mk(tmp_path)
    job_id, step, spr = "jobA", 5, 3
    sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)

    e0 = pipeline.seal_fragment(sealer, store, step, _rank_shards(0, spr),
                                index_base=0)
    e1 = pipeline.seal_fragment(sealer, store, step, _rank_shards(1, spr),
                                index_base=spr)
    res = pipeline.aggregate_and_commit(
        store, anchor, job_id=job_id, epoch=0, step=step, seal_incarnation=0,
        entries=e0 + e1, layout={"world_size": 2})

    assert res.committed is True
    # EXACTLY one anchor append for the global commit, not one per rank.
    assert _n_commit_records(os.path.join(str(tmp_path), "ledger")) == 1
    # the single manifest spans both ranks' shards.
    raw = store.get(f"{job_id}/manifests/{res.manifest_digest_hex}.manifest")
    m = Manifest.from_canonical_bytes(raw)
    assert [s.index for s in m.shards] == list(range(2 * spr))


def test_cross_rank_recover_reconstructs_both(tmp_path):
    store, anchor = _mk(tmp_path)
    job_id, step, spr = "jobB", 9, 2
    sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
    s0, s1 = _rank_shards(0, spr), _rank_shards(1, spr)
    e0 = pipeline.seal_fragment(sealer, store, step, s0, index_base=0)
    e1 = pipeline.seal_fragment(sealer, store, step, s1, index_base=spr)
    pipeline.aggregate_and_commit(store, anchor, job_id=job_id, epoch=0,
                                  step=step, seal_incarnation=0,
                                  entries=e0 + e1)

    rs = recover(_JOB_KEY, job_id, ("A", "B"), ("d0", "d1"), anchor, store)
    assert rs.shards == s0 + s1          # whole set, in global index order
    assert rs.step == step


def test_duplicate_global_index_refused(tmp_path):
    store, anchor = _mk(tmp_path)
    sealer = Sealer(_JOB_KEY, "jobC", epoch=0, incarnation=0)
    e0 = pipeline.seal_fragment(sealer, store, 1, _rank_shards(0, 2), index_base=0)
    # rank 1 wrongly starts at 0 too: overlapping (step, index) under one key.
    e1bad = pipeline.seal_fragment(sealer, store, 1, _rank_shards(1, 2),
                                   index_base=0)
    with pytest.raises(ValueError, match="duplicate global shard index"):
        pipeline.aggregate_and_commit(store, anchor, job_id="jobC", epoch=0,
                                      step=1, seal_incarnation=0,
                                      entries=e0 + e1bad)


def test_missing_remote_shard_refused_at_recovery(tmp_path):
    store, anchor = _mk(tmp_path)
    job_id, step, spr = "jobD", 3, 2
    sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
    e0 = pipeline.seal_fragment(sealer, store, step, _rank_shards(0, spr),
                                index_base=0)
    e1 = pipeline.seal_fragment(sealer, store, step, _rank_shards(1, spr),
                                index_base=spr)
    pipeline.aggregate_and_commit(store, anchor, job_id=job_id, epoch=0,
                                  step=step, seal_incarnation=0,
                                  entries=e0 + e1)
    # the operator deletes rank 1's first shard object.
    os.remove(store._path(e1[0].name))
    with pytest.raises(RollbackRefused, match="shard missing"):
        recover(_JOB_KEY, job_id, ("A", "B"), ("d0", "d1"), anchor, store)


def test_foreign_remote_shard_refused_at_recovery(tmp_path):
    store, anchor = _mk(tmp_path)
    job_id, step, spr = "jobE", 4, 2
    sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
    e0 = pipeline.seal_fragment(sealer, store, step, _rank_shards(0, spr),
                                index_base=0)
    e1 = pipeline.seal_fragment(sealer, store, step, _rank_shards(1, spr),
                                index_base=spr)
    pipeline.aggregate_and_commit(store, anchor, job_id=job_id, epoch=0,
                                  step=step, seal_incarnation=0,
                                  entries=e0 + e1)
    # substitute a foreign ciphertext for rank 1's shard (digest will mismatch).
    store.put(e1[0].name, b"foreign-bytes-not-the-sealed-shard")
    with pytest.raises(RollbackRefused, match="digest mismatch"):
        recover(_JOB_KEY, job_id, ("A", "B"), ("d0", "d1"), anchor, store)


# --- layer 2: genuine two-process gloo rendezvous -----------------------------

def _dist_worker(rank, world_size, tmpdir, resdir):
    import torch.distributed as dist
    ok = {"rank": rank}
    try:
        init_file = os.path.join(tmpdir, "pg_init")
        dist.init_process_group(backend="gloo",
                                init_method=f"file://{init_file}",
                                rank=rank, world_size=world_size)
        job_id, step, spr = "jobDist", 7, 2
        store = LocalDirStore(os.path.join(tmpdir, "store"))
        anchor = LocalFileAnchor(os.path.join(tmpdir, "ledger"), _ID_KEY)
        sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
        shards = _rank_shards(rank, spr)
        res = pipeline.commit_global(
            sealer, store, anchor, step=step, shards=shards, rank=rank,
            world_size=world_size, index_base=rank * spr,
            layout={"world_size": world_size}, barrier=dist.barrier)

        gathered = [None] * world_size
        dist.all_gather_object(
            gathered, {"index_base": rank * spr,
                       "plain": [hashlib.sha256(s).hexdigest() for s in shards]})

        ok["world_size"] = dist.get_world_size()
        ok["committed"] = (bool(res.committed) if res is not None else None)
        if rank == 0:
            ok["n_commit_records"] = _n_commit_records(
                os.path.join(tmpdir, "ledger"))
            rs = recover(_JOB_KEY, job_id, ("A", "B"), ("d0", "d1"),
                         anchor, store)
            expected = {}
            for g in gathered:
                for k, dg in enumerate(g["plain"]):
                    expected[g["index_base"] + k] = dg
            got = [hashlib.sha256(p).hexdigest() for p in rs.shards]
            ok["n_recovered"] = len(rs.shards)
            ok["recover_matches"] = (
                len(got) == len(expected)
                and all(got[i] == expected[i] for i in range(len(got))))
        else:
            # cross-rank digest-match gate, obtained THROUGH the anchor: this
            # rank's sealed digests appear in the single anchored manifest.
            with open(os.path.join(tmpdir, "ledger")) as f:
                commits = [json.loads(x)["record"] for x in f.read().splitlines()
                           if x and json.loads(x)["record"]["type"] == "commit"]
            d_hex = commits[-1]["manifest_digest"]
            m = Manifest.from_canonical_bytes(
                store.get(f"{job_id}/manifests/{d_hex}.manifest"))
            man = {s.digest_hex for s in m.shards}
            frag = pipeline.read_fragment(store, job_id, step, rank)
            ok["my_digests_in_manifest"] = all(e.digest_hex in man for e in frag)
            ok["manifest_spans"] = len(m.shards)
    except Exception as e:  # record the failure so the parent can assert on it
        ok["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            import torch.distributed as dist
            if dist.is_initialized():
                dist.destroy_process_group()
        except Exception:
            pass
    with open(os.path.join(resdir, f"rank{rank}.json"), "w") as f:
        json.dump(ok, f)


def test_two_process_gloo_commit_and_recover(tmp_path):
    import torch.distributed as dist
    if not (dist.is_available() and dist.is_gloo_available()):
        pytest.skip("gloo backend unavailable")
    # torch.distributed object collectives need numpy; the two-VM run installs
    # it, but a bare checkout may not have it, so skip rather than fail there.
    pytest.importorskip("numpy")
    import torch.multiprocessing as mp

    resdir = os.path.join(str(tmp_path), "res")
    os.makedirs(resdir, exist_ok=True)
    mp.spawn(_dist_worker, args=(2, str(tmp_path), resdir), nprocs=2, join=True)

    r0 = json.load(open(os.path.join(resdir, "rank0.json")))
    r1 = json.load(open(os.path.join(resdir, "rank1.json")))
    assert "error" not in r0, r0.get("error")
    assert "error" not in r1, r1.get("error")
    assert r0["world_size"] == 2 and r1["world_size"] == 2
    assert r0["committed"] is True          # only rank 0 holds the commit point
    assert r1["committed"] is None          # rank 1 does not append
    assert r0["n_commit_records"] == 1      # EXACTLY one append per global commit
    assert r0["n_recovered"] == 4           # 2 ranks x 2 shards
    assert r0["recover_matches"] is True    # cross-rank plaintext reconstructed
    assert r1["my_digests_in_manifest"] is True
    assert r1["manifest_spans"] == 4
