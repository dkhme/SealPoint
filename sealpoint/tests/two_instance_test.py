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
import socket

import pytest

from .. import pipeline
from ..anchor import LocalFileAnchor
from ..crypto import Sealer
from ..manifest import Manifest
from ..recovery import RollbackRefused, recover, recover_group
from ..storage import _restore_stage, load_sealed_group, save_sealed
from ..store import LocalDirStore

_JOB_KEY = hashlib.sha256(b"two-instance-test-job-key").digest()
_ID_KEY = b"x" * 32


def _mk(tmp_path):
    store = LocalDirStore(os.path.join(str(tmp_path), "store"))
    anchor = LocalFileAnchor(os.path.join(str(tmp_path), "ledger"), _ID_KEY)
    return store, anchor


def _rank_shards(rank, n, size=1024):
    return [(f"r{rank}s{i}".encode() * (size // 8 + 1))[:size] for i in range(n)]


def _set_gloo_loopback():
    """Make local Gloo tests independent of host-name DNS configuration."""
    interfaces = {name for _index, name in socket.if_nameindex()}
    for candidate in ("lo0", "lo"):
        if candidate in interfaces:
            os.environ.setdefault("GLOO_SOCKET_IFNAME", candidate)
            return


def _n_records(ledger_path, record_type):
    with open(ledger_path) as f:
        lines = [json.loads(x) for x in f.read().splitlines() if x]
    return sum(1 for line in lines
               if line["record"]["type"] == record_type)


def _n_commit_records(ledger_path):
    return _n_records(ledger_path, "commit")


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


def test_rank_aware_indices_are_unique_for_unequal_counts(tmp_path):
    store, _anchor = _mk(tmp_path)
    sealer = Sealer(_JOB_KEY, "jobUnequal", epoch=4, incarnation=9)
    step = 17
    shared = b"same plaintext at local shard zero"
    e0 = pipeline.seal_rank_fragment(
        sealer, store, step, [shared, b"rank0-1", b"rank0-2"],
        rank=0, world_size=2)
    e1 = pipeline.seal_rank_fragment(
        sealer, store, step, [shared], rank=1, world_size=2)

    assert [e.index for e in e0] == [0, 2, 4]
    assert [e.index for e in e1] == [1]
    indices = [e.index for e in e0 + e1]
    assert len(indices) == len(set(indices))
    assert store.get(e0[0].name) != store.get(e1[0].name)


@pytest.mark.parametrize(
    "rank,world_size,local_index",
    [(-1, 2, 0), (2, 2, 0), (0, 0, 0), (0, 2, -1)],
)
def test_rank_aware_index_rejects_invalid_coordinates(
        rank, world_size, local_index):
    with pytest.raises(ValueError):
        pipeline.rank_shard_index(rank, world_size, local_index)


def test_rank_aware_index_rejects_32_bit_overflow():
    with pytest.raises(ValueError, match="32-bit"):
        pipeline.rank_shard_index(0, 2, 1 << 31)


def test_restore_staging_is_rank_specific(tmp_path):
    root = str(tmp_path)
    p0 = _restore_stage(root, "jobStage", 12, rank=0)
    p1 = _restore_stage(root, "jobStage", 12, rank=1)
    assert p0 != p1
    assert p0.endswith("jobStage-restore-i12-rank0")
    assert p1.endswith("jobStage-restore-i12-rank1")
    assert _restore_stage(root, "jobStage", 12).endswith(
        "jobStage-restore-i12")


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
        _set_gloo_loopback()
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
            world_size=world_size,
            layout={"world_size": world_size}, barrier=dist.barrier)

        gathered = [None] * world_size
        dist.all_gather_object(
            gathered, {"indices": [pipeline.rank_shard_index(
                                        rank, world_size, i)
                                    for i in range(len(shards))],
                       "plain": [hashlib.sha256(s).hexdigest() for s in shards]})

        ok["world_size"] = dist.get_world_size()
        ok["committed"] = (bool(res.committed) if res is not None else None)
        rs = recover_group(
            _JOB_KEY, job_id, ("A", "B"), ("d0", "d1"), anchor, store)
        expected = {}
        for group in gathered:
            expected.update(zip(group["indices"], group["plain"]))
        got = [hashlib.sha256(p).hexdigest() for p in rs.shards]
        ordered_expected = [expected[i] for i in sorted(expected)]
        ok["n_recovered"] = len(rs.shards)
        ok["recover_matches"] = got == ordered_expected
        ok["decision"] = {
            "step": rs.step,
            "old_epoch": rs.old_epoch,
            "new_epoch": rs.new_epoch,
            "incarnation": rs.incarnation,
        }
        if rank == 0:
            ledger = os.path.join(tmpdir, "ledger")
            ok["n_commit_records"] = _n_records(ledger, "commit")
            ok["n_admission_records"] = _n_records(ledger, "admission")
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


def _dist_refusal_worker(rank, world_size, tmpdir, resdir):
    """Delete one committed shard and prove no rank reaches DCP.load."""
    import torch.distributed as dist
    import torch.distributed.checkpoint as dcp

    out = {"rank": rank}
    marker = os.path.join(resdir, f"rank{rank}.entered_dcp")
    try:
        _set_gloo_loopback()
        init_file = os.path.join(tmpdir, "pg_init")
        dist.init_process_group(backend="gloo",
                                init_method=f"file://{init_file}",
                                rank=rank, world_size=world_size)
        job_id, step = "jobRefusal", 8
        store = LocalDirStore(os.path.join(tmpdir, "store"))
        anchor = LocalFileAnchor(os.path.join(tmpdir, "ledger"), _ID_KEY)
        sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
        pipeline.commit_global(
            sealer, store, anchor, step=step,
            shards=_rank_shards(rank, 1), rank=rank, world_size=world_size,
            barrier=dist.barrier)

        if rank == 0:
            victim = pipeline.read_fragment(store, job_id, step, 1)[0].name
            os.remove(store._path(victim))
        dist.barrier()

        original_load = dcp.load

        def marked_load(*args, **kwargs):
            with open(marker, "w") as fh:
                fh.write("entered")
            return original_load(*args, **kwargs)

        dcp.load = marked_load
        try:
            load_sealed_group(
                {}, _JOB_KEY, job_id, ("A", "B"), ("d0", "d1"),
                anchor, store, staging_root=os.path.join(tmpdir, "stage"))
            out["unexpected_success"] = True
        except RollbackRefused as exc:
            out["refusal"] = str(exc)
        finally:
            dcp.load = original_load

        out["entered_dcp"] = os.path.exists(marker)
        if rank == 0:
            out["n_admission_records"] = _n_records(
                os.path.join(tmpdir, "ledger"), "admission")
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if dist.is_initialized():
                dist.destroy_process_group()
        except Exception:
            pass
    with open(os.path.join(resdir, f"refusal-rank{rank}.json"), "w") as fh:
        json.dump(out, fh)


def _dist_disagreement_worker(rank, world_size, tmpdir, resdir):
    """Different proposals must be refused before rank 0 appends."""
    import torch.distributed as dist

    out = {"rank": rank}
    try:
        _set_gloo_loopback()
        init_file = os.path.join(tmpdir, "pg_init")
        dist.init_process_group(backend="gloo",
                                init_method=f"file://{init_file}",
                                rank=rank, world_size=world_size)
        job_id, step = "jobDisagreement", 9
        store = LocalDirStore(os.path.join(tmpdir, "store"))
        anchor = LocalFileAnchor(os.path.join(tmpdir, "ledger"), _ID_KEY)
        sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
        pipeline.commit_global(
            sealer, store, anchor, step=step,
            shards=_rank_shards(rank, 1), rank=rank, world_size=world_size,
            barrier=dist.barrier)

        membership = (("A", "B") if rank == 0 else ("A", "C"))
        try:
            recover_group(_JOB_KEY, job_id, membership, ("d0", "d1"),
                          anchor, store)
            out["unexpected_success"] = True
        except RollbackRefused as exc:
            out["refusal"] = str(exc)
        if rank == 0:
            out["n_admission_records"] = _n_records(
                os.path.join(tmpdir, "ledger"), "admission")
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if dist.is_initialized():
                dist.destroy_process_group()
        except Exception:
            pass
    with open(os.path.join(resdir, f"disagreement-rank{rank}.json"), "w") as fh:
        json.dump(out, fh)


def _dist_one_rank_receipt_failure_worker(rank, world_size, tmpdir, resdir):
    """One rank rejects the receipt identity; every rank must refuse."""
    import torch.distributed as dist

    out = {"rank": rank}
    try:
        _set_gloo_loopback()
        init_file = os.path.join(tmpdir, "pg_init")
        dist.init_process_group(backend="gloo",
                                init_method=f"file://{init_file}",
                                rank=rank, world_size=world_size)
        job_id, step = "jobReceiptDisagreement", 10
        store = LocalDirStore(os.path.join(tmpdir, "store"))
        correct_anchor = LocalFileAnchor(os.path.join(tmpdir, "ledger"), _ID_KEY)
        sealer = Sealer(_JOB_KEY, job_id, epoch=0, incarnation=0)
        pipeline.commit_global(
            sealer, store, correct_anchor, step=step,
            shards=_rank_shards(rank, 1), rank=rank, world_size=world_size,
            barrier=dist.barrier)

        # Rank 1 pins the wrong service identity. Rank 0 still coordinates the
        # sole append, but no rank may return when one verifier rejects it.
        local_anchor = (correct_anchor if rank == 0 else
                        LocalFileAnchor(os.path.join(tmpdir, "ledger"),
                                        b"wrong-pinned-service-identity"))
        try:
            recover_group(_JOB_KEY, job_id, ("A", "B"), ("d0", "d1"),
                          local_anchor, store)
            out["unexpected_success"] = True
        except RollbackRefused as exc:
            out["refusal"] = str(exc)
        if rank == 0:
            out["n_admission_records"] = _n_records(
                os.path.join(tmpdir, "ledger"), "admission")
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if dist.is_initialized():
                dist.destroy_process_group()
        except Exception:
            pass
    with open(os.path.join(resdir, f"receipt-rank{rank}.json"), "w") as fh:
        json.dump(out, fh)


def _dist_dcp_load_worker(rank, world_size, tmpdir, resdir):
    """Load one DCP checkpoint through distinct per-rank staging paths."""
    import torch
    import torch.distributed as dist

    out = {"rank": rank}
    try:
        _set_gloo_loopback()
        init_file = os.path.join(tmpdir, "pg_init")
        dist.init_process_group(backend="gloo",
                                init_method=f"file://{init_file}",
                                rank=rank, world_size=world_size)
        job_id = "jobDcpGroup"
        store = LocalDirStore(os.path.join(tmpdir, "store"))
        anchor = LocalFileAnchor(os.path.join(tmpdir, "ledger"), _ID_KEY)
        target = {
            "weights": torch.zeros(8, dtype=torch.float32),
            "step": torch.tensor([0]),
        }
        recovered = load_sealed_group(
            target, _JOB_KEY, job_id, ("A", "B"), ("d0", "d1"),
            anchor, store, staging_root=os.path.join(tmpdir, "stage"),
            keep_staging=True)
        stage = _restore_stage(os.path.join(tmpdir, "stage"), job_id,
                               recovered.incarnation, rank=rank)
        out["loaded"] = (
            torch.equal(target["weights"], torch.arange(8, dtype=torch.float32))
            and target["step"].item() == 23)
        out["stage"] = stage
        out["stage_files"] = sorted(os.listdir(stage))
        out["decision"] = {
            "step": recovered.step,
            "new_epoch": recovered.new_epoch,
            "incarnation": recovered.incarnation,
        }
        dist.barrier()
        if rank == 0:
            out["n_admission_records"] = _n_records(
                os.path.join(tmpdir, "ledger"), "admission")
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if dist.is_initialized():
                dist.destroy_process_group()
        except Exception:
            pass
    with open(os.path.join(resdir, f"dcp-rank{rank}.json"), "w") as fh:
        json.dump(out, fh)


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
    assert r0["n_admission_records"] == 1   # EXACTLY one admission per group
    assert r0["n_recovered"] == r1["n_recovered"] == 4
    assert r0["recover_matches"] is True
    assert r1["recover_matches"] is True
    assert r0["decision"] == r1["decision"]
    assert r1["my_digests_in_manifest"] is True
    assert r1["manifest_spans"] == 4


def test_two_process_gloo_uniform_refusal_before_dcp(tmp_path):
    import torch.distributed as dist
    if not (dist.is_available() and dist.is_gloo_available()):
        pytest.skip("gloo backend unavailable")
    pytest.importorskip("numpy")
    import torch.multiprocessing as mp

    resdir = os.path.join(str(tmp_path), "res")
    os.makedirs(resdir, exist_ok=True)
    mp.spawn(_dist_refusal_worker, args=(2, str(tmp_path), resdir),
             nprocs=2, join=True)

    r0 = json.load(open(os.path.join(resdir, "refusal-rank0.json")))
    r1 = json.load(open(os.path.join(resdir, "refusal-rank1.json")))
    assert "error" not in r0, r0.get("error")
    assert "error" not in r1, r1.get("error")
    assert "unexpected_success" not in r0
    assert "unexpected_success" not in r1
    assert r0["refusal"] == r1["refusal"]
    assert "shard missing" in r0["refusal"]
    assert r0["entered_dcp"] is False
    assert r1["entered_dcp"] is False
    assert r0["n_admission_records"] == 1


def test_two_process_gloo_disagreed_proposal_refused_before_admission(tmp_path):
    import torch.distributed as dist
    if not (dist.is_available() and dist.is_gloo_available()):
        pytest.skip("gloo backend unavailable")
    pytest.importorskip("numpy")
    import torch.multiprocessing as mp

    resdir = os.path.join(str(tmp_path), "res")
    os.makedirs(resdir, exist_ok=True)
    mp.spawn(_dist_disagreement_worker, args=(2, str(tmp_path), resdir),
             nprocs=2, join=True)

    r0 = json.load(open(os.path.join(resdir, "disagreement-rank0.json")))
    r1 = json.load(open(os.path.join(resdir, "disagreement-rank1.json")))
    assert "error" not in r0, r0.get("error")
    assert "error" not in r1, r1.get("error")
    assert "unexpected_success" not in r0
    assert "unexpected_success" not in r1
    assert r0["refusal"] == r1["refusal"]
    assert "different recovery membership" in r0["refusal"]
    assert r0["n_admission_records"] == 0


def test_two_process_gloo_one_rank_receipt_failure_is_collective(tmp_path):
    import torch.distributed as dist
    if not (dist.is_available() and dist.is_gloo_available()):
        pytest.skip("gloo backend unavailable")
    pytest.importorskip("numpy")
    import torch.multiprocessing as mp

    resdir = os.path.join(str(tmp_path), "res")
    os.makedirs(resdir, exist_ok=True)
    mp.spawn(_dist_one_rank_receipt_failure_worker,
             args=(2, str(tmp_path), resdir), nprocs=2, join=True)

    r0 = json.load(open(os.path.join(resdir, "receipt-rank0.json")))
    r1 = json.load(open(os.path.join(resdir, "receipt-rank1.json")))
    assert "error" not in r0, r0.get("error")
    assert "error" not in r1, r1.get("error")
    assert "unexpected_success" not in r0
    assert "unexpected_success" not in r1
    assert r0["refusal"] == r1["refusal"]
    assert "rank 1" in r0["refusal"]
    assert "pinned service identity" in r0["refusal"]
    assert r0["n_admission_records"] == 1


def test_two_process_gloo_group_dcp_load_uses_separate_staging(tmp_path):
    import torch
    import torch.distributed as dist
    if not (dist.is_available() and dist.is_gloo_available()):
        pytest.skip("gloo backend unavailable")
    pytest.importorskip("numpy")
    import torch.multiprocessing as mp

    store, anchor = _mk(tmp_path)
    state = {
        "weights": torch.arange(8, dtype=torch.float32),
        "step": torch.tensor([23]),
    }
    save_sealed(
        state, Sealer(_JOB_KEY, "jobDcpGroup", epoch=0, incarnation=0),
        store, anchor, step=23,
        staging_root=os.path.join(str(tmp_path), "save-stage"))

    resdir = os.path.join(str(tmp_path), "res")
    os.makedirs(resdir, exist_ok=True)
    mp.spawn(_dist_dcp_load_worker, args=(2, str(tmp_path), resdir),
             nprocs=2, join=True)

    r0 = json.load(open(os.path.join(resdir, "dcp-rank0.json")))
    r1 = json.load(open(os.path.join(resdir, "dcp-rank1.json")))
    assert "error" not in r0, r0.get("error")
    assert "error" not in r1, r1.get("error")
    assert r0["loaded"] is True and r1["loaded"] is True
    assert r0["decision"] == r1["decision"]
    assert r0["stage"] != r1["stage"]
    assert r0["stage_files"] and r1["stage_files"]
    assert r0["n_admission_records"] == 1
