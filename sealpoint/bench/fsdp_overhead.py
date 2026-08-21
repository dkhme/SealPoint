"""RQ1's steady-state overhead, against a real FSDP training job.

WHY THIS EXISTS. Section 8's RQ1 sets a target: steady-state overhead below
3% at a five-minute commit interval. Nothing in the artifact could measure
that. `cloud_commit.stage_async_overlap` drives a matmul proxy whose step is
about 16 ms, so "commit every ten steps" is an interval of roughly 165 ms
against a commit that takes tens of seconds. That configuration does not
measure overhead at a cadence anyone would deploy, and the ratio it produces
is a statement about the request rate rather than about the system.

It also means Section 8's setup paragraph, which says the workloads are dense
transformers of 1.5B and 3B parameters under FSDP, described something that
had never run. This module runs it: a real dense decoder, really sharded by
FSDP across the rank set, with the optimizer state that dominates the
checkpoint, committed through the real pipeline.

WHAT IT MEASURES, AND WHAT IT DERIVES. Brute-forcing a five-minute interval
costs hours of H100 time per arm per seed, so the measurement is separated
from the extrapolation and each is labelled:

  measured, directly
    b   baseline step time with no commits at all
    s   the phase-one stall, which is what the training thread waits for
    c   phase-two wall duration, which runs off the training thread
    f   the contention factor: step time WHILE a commit is in flight,
        divided by b. This is the number that decides whether asynchrony
        actually helps, and it is a property of the machine rather than of
        the interval, which is why it can be measured at a short interval
        and applied at a long one.
    the end-to-end overhead at the interval actually run, as a cross-check
    on the model below

  derived, from those four
    overhead(I) = (s + c * (f - 1)) / I

    Reading: every interval pays the stall once, and pays for the slowdown
    that a background commit inflicts on training while it runs. If f is 1,
    asynchrony is free and only the stall counts. If f is large, asynchrony
    moves the cost without removing it, which is exactly what the paper says
    of the synchronous-versus-asynchronous ablation.

The synchronous arm needs no model: overhead_sync(I) = (s + c) / I, since the
training thread waits for both phases.

The four arms are the bottom four rungs of Section 8's baseline ladder, run
against one workload so they are actually comparable:

    train_only        the denominator, and rung 1's neighbour
    dcp_plain         plaintext DCP, no sealing, no manifest, no anchor.
                      This is ladder rung 1, the floor the training stack
                      already pays today.
    dcp_plain_async   the same plaintext checkpoint with the PERSIST phase
                      moved off the training thread. This is ladder rung 5,
                      the named-SOTA comparator: moving persistence off the
                      critical path is the mechanism CheckFreq
                      (mohan2021checkfreq) and Gemini (wang2023gemini) both
                      rest on. It is that MECHANISM that is reproduced here,
                      not either system: neither system's adaptive frequency
                      tuning nor Gemini's in-memory peer placement is
                      implemented, and the arm is named for what it does
                      rather than for a paper. The difference between this arm
                      and sealpoint_async is the price of confidentiality and
                      freshness with everything else held equal, which is the
                      comparison the evaluation exists to make.
    sealpoint_sync    the full commit on the training thread
    sealpoint_async   the full commit off the training thread

Every number here is per rank. A commit is a global event with exactly one
anchor append, so rank 0 aggregates; the overhead a training job feels is
local, so each rank reports its own steps.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import time
import traceback
from dataclasses import asdict, dataclass

from .. import __version__
from ..async_commit import CommitInFlight, CommitScheduler
from ..crypto import AEAD_MAX_SHARD_BYTES, Sealer
from ..keyrelease import bench_job_key
from ..sealpool import SealPool
from ..storage import DEFAULT_CHUNK_BYTES, phase_one_snapshot
from .cloud_commit import (_build_anchor as _cc_build_anchor, _build_store,
                           _gcp_metadata, _gpu_provenance)

MIB = 1024 * 1024

# Presets sized so that the SHARDED optimizer state per rank lands near the
# 21 GiB figure Section 8's arithmetic already uses. At fp32 a dense model
# costs 16 bytes per parameter once Adam's two moments and the gradient are
# counted, so 3B parameters over two ranks is about 22 GiB per rank. The
# paper's state size is therefore a consequence of the workload rather than a
# constant someone chose, which is what retires RQ5's configured-denominator
# caveat.
PRESETS = {
    # name:  (hidden, layers, heads, vocab)   approximate parameter count
    "tiny": (128, 2, 4, 1024),          # pre-flight only, not a paper config
    "89m": (512, 12, 8, 50257),         # 8.9e7, 1.00 GiB per rank, see below
    "124m": (768, 12, 12, 50257),       # 1.63e8 exactly, GPT-2 base geometry
    "608m": (1536, 16, 12, 50257),      # 6.08e8 exactly, see below
    "1.5b": (2048, 28, 16, 50257),      # 1.62e9 exactly
    "3b": (2560, 36, 20, 50257),        # 3.09e9 exactly
}

# Why `89m` exists, added 2026-08-08. The contention factor is not flat in state
# size and it rises steeply as the state shrinks: 1.1277 at 18.07 GiB, 1.1335 at
# 6.80, then 1.2671 at 1.82. Since the 3 percent crossover is
# (stall + phase_two*(f-1))/0.03, and both stall and phase two fall roughly
# linearly with size while f rises, it is NOT determined by the data in hand
# whether the crossover keeps falling below 1.82 GiB or flattens into a floor.
# The two outcomes say opposite things about the design:
#
#   f near 1.30 at 1.00 GiB  ->  crossover about 197 s, so the target IS met at
#                                small states and the paper can bound where
#   f near 1.55               ->  crossover about 323 s, so shrinking the state
#                                stops helping and there is a floor no size clears
#
# 512 hidden with 12 layers puts the point at exactly 1.00 GiB, a 1.82x reduction,
# at the same depth as 124m so the change is width rather than depth. 12 heads
# does not divide 512, so this preset uses 8; 512/8 = 64 per head, as in 124m.
# Going smaller than this is not useful with a 50257 vocabulary: the token
# embedding and the untied output projection alone are 0.87 GiB of the state and
# do not shrink with either depth or width.

# Why `608m` exists, added 2026-07-31. Overhead against state size is a curve,
# not a point, and the measured points either side of this one are 1.82 GiB and
# 18.07 GiB per rank: a factor of ten with nothing in between. 608m puts a
# measurement at 6.80 GiB, so the four points run 1.82, 6.80, 18.07, 34.54 and
# the spacing never exceeds 3.7x. It costs about twenty minutes of instance
# time, which is the cheapest evidence on this list that the relationship is
# the linear one the model assumes.
#
# The counts above are exact, taken by building each preset on the `meta`
# device and counting parameters, not from the arithmetic in the paragraph
# above. `124m` really holds 1.63e8 parameters and its name is nominal; it is
# kept because every number already recorded was measured under it.

# HARD CEILING ON SHARD SIZE, found by hitting it on 2026-07-31, FIXED the
# same day by chunking (see docs/decisions/SHARD-CHUNKING.md).
#
# `cryptography`'s AEAD raises `OverflowError: Data or associated data too
# long. Max 2**31 - 1 bytes` for any single seal or unseal above 2 GiB. Phase
# two used to treat each file DCP produced as one shard, and DCP writes one
# file per rank, so the largest shard was the whole per-rank state and any
# state above 2 GiB FAILED TO SEAL, against a paper target of 21 GiB.
#
# It is a library limit and not an algorithm one, the same shape as RQ1a:
# RFC 8452 permits about 2**36 bytes per invocation, some 64 GiB. storage.py
# now splits each DCP file into chunks of at most storage.DEFAULT_CHUNK_BYTES
# and seals each chunk as its own shard, which the design always allowed: the
# manifest carries an arbitrary shard count and every shard gets its own
# nonce, AAD, and digest.
#
# AEAD_MAX_SHARD_BYTES and DEFAULT_CHUNK_BYTES are imported at the top of this
# module rather than redefined here, because two copies of a limit are how the
# two drift. The `124m` preset predates the fix and stays, since every number
# already recorded came from it: 1.24e8 parameters at 12 bytes each is about
# 1.5 GB in two files, under the ceiling and therefore unchunked and
# byte-identical either side of the fix. It is a measured configuration, not
# the paper's headline configuration, and any result from it must state its
# state size.

# Fewest contended steps from which this bench will average a contention
# factor. Twenty is not a statistical claim, it is a floor below which a single
# outlier dominates the mean: with three samples one 1933 ms step produced a
# contention factor of 12.56 where 626 samples of the same configuration gave
# 1.33.
MIN_CONTENDED_STEPS = 20

# What a CHECKPOINT costs per parameter, which is not what a training step
# costs. fp32 weights plus Adam's two moments are saved; the gradient is
# transient and is not in the state dict, so counting it would overstate the
# checkpoint by a third. The bench also records the bytes the snapshot
# actually produced, and that measured figure is the one to trust: this
# constant only sizes the presets and sets an expectation to check against.
BYTES_PER_PARAM_FP32_ADAM_CHECKPOINTED = 12   # 4 weight + 4 Adam m + 4 Adam v


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------

@dataclass
class Series:
    label: str
    n: int
    mean_ms: float
    median_ms: float
    sd_ms: float
    min_ms: float
    max_ms: float
    note: str = ""


def _series(label: str, samples: list[float], note: str = "") -> Series:
    if not samples:
        return Series(label, 0, 0.0, 0.0, 0.0, 0.0, 0.0,
                      note=(note + " NO SAMPLES").strip())
    return Series(
        label=label, n=len(samples),
        mean_ms=statistics.fmean(samples),
        median_ms=statistics.median(samples),
        sd_ms=(statistics.stdev(samples) if len(samples) > 1 else 0.0),
        min_ms=min(samples), max_ms=max(samples), note=note)


def _git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True,
                             text=True, timeout=5, check=False)
        return out.stdout.strip() or None
    except Exception:                                       # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# the model
# ---------------------------------------------------------------------------

def _build_model(hidden: int, layers: int, heads: int, vocab: int,
                 seq: int):
    """A dense decoder, deliberately plain.

    Not a contribution and not tuned: what the checkpoint lifecycle cares
    about is the SIZE and SHAPE of the state, so the model needs to be a
    realistic parameter and optimizer footprint under FSDP and nothing more.
    Using a stock transformer block rather than a bespoke one also means the
    sharding behaviour is the sharding behaviour a reader would get.
    """
    import torch                                            # noqa: PLC0415
    from torch import nn                                    # noqa: PLC0415

    class Block(nn.Module):
        def __init__(self):
            super().__init__()
            self.ln1 = nn.LayerNorm(hidden)
            self.attn = nn.MultiheadAttention(hidden, heads, batch_first=True)
            self.ln2 = nn.LayerNorm(hidden)
            self.mlp = nn.Sequential(
                nn.Linear(hidden, 4 * hidden),
                nn.GELU(),
                nn.Linear(4 * hidden, hidden),
            )

        def forward(self, x, mask):
            h = self.ln1(x)
            a, _ = self.attn(h, h, h, attn_mask=mask, need_weights=False)
            x = x + a
            return x + self.mlp(self.ln2(x))

    class Decoder(nn.Module):
        def __init__(self):
            super().__init__()
            self.embed = nn.Embedding(vocab, hidden)
            self.pos = nn.Embedding(seq, hidden)
            self.blocks = nn.ModuleList([Block() for _ in range(layers)])
            self.ln_f = nn.LayerNorm(hidden)
            self.head = nn.Linear(hidden, vocab, bias=False)

        def forward(self, idx, mask):
            b, t = idx.shape
            pos = torch.arange(t, device=idx.device)
            x = self.embed(idx) + self.pos(pos)[None, :, :]
            for blk in self.blocks:
                x = blk(x, mask)
            return self.head(self.ln_f(x))

    return Decoder(), Block


def _wrap_fsdp(model, block_cls, device: str, rank: int,
               strategy: str = "full_shard"):
    """Shard the model across the rank set.

    FSDP is what makes the per-rank state a SHARD rather than a copy, which
    is the whole reason this paper's commit is a per-rank object with a
    disjoint global index range. Without it the benchmark would checkpoint
    the same bytes on every rank and the cross-rank manifest would be
    measuring duplication.
    """
    import torch                                            # noqa: PLC0415
    from torch.distributed.fsdp import (                    # noqa: PLC0415
        FullyShardedDataParallel as FSDP, ShardingStrategy)
    from torch.distributed.fsdp.wrap import (                # noqa: PLC0415
        transformer_auto_wrap_policy)
    import functools                                        # noqa: PLC0415

    policy = functools.partial(transformer_auto_wrap_policy,
                              transformer_layer_cls={block_cls})
    # device_id is passed ALWAYS, never left to auto-detection. FSDP picks a
    # compute device by probing the available accelerators, which on a
    # developer machine selects the one the pre-flight is deliberately not
    # using (an Apple GPU, where it then fails on a missing attribute), and on
    # a multi-GPU host could select a device other than the one this rank set
    # its tensors on. Being explicit makes the pre-flight possible and makes
    # the instance run say which device it sharded onto.
    # Which sharding strategy is a first-class experimental choice on this
    # platform, not a tuning detail, because confidential A3 gives one GPU per
    # VM so every collective crosses the ordinary network. Measured here:
    # FULL_SHARD on 1.5B parameters costs about 87 s per step, because it
    # all-gathers parameters for the forward and again for the backward and
    # then reduce-scatters gradients, roughly 18 GB of traffic per step over a
    # 25 Gbps link. SHARD_GRAD_OP keeps parameters resident and shards only
    # the optimizer state and gradients, which removes both parameter
    # all-gathers. It still shards the optimizer state, and the optimizer
    # state is two thirds of the checkpoint, so the per-rank checkpoint stays
    # large and the quantity this paper cares about is unchanged.
    strat = {"full_shard": ShardingStrategy.FULL_SHARD,
             "shard_grad_op": ShardingStrategy.SHARD_GRAD_OP}[strategy]
    kwargs = dict(auto_wrap_policy=policy,
                  sharding_strategy=strat,
                  use_orig_params=True,
                  device_id=(torch.device("cuda", torch.cuda.current_device())
                             if device == "cuda" else torch.device("cpu")))
    return FSDP(model, **kwargs)


def _state_dict(model, optimizer) -> dict:
    """The DCP-style state dict for THIS rank's shard.

    Uses ``torch.distributed.checkpoint.state_dict.get_state_dict``, which is
    the supported way to obtain sharded model and optimizer state that
    ``dcp.save`` can write. The optimizer half is not optional: Adam's two
    moments are two thirds of the checkpoint, so a benchmark that saved only
    weights would understate the commit by roughly three times and every
    overhead number downstream of it.
    """
    from torch.distributed.checkpoint.state_dict import (    # noqa: PLC0415
        get_state_dict)
    msd, osd = get_state_dict(model, optimizer)
    return {"model": msd, "optim": osd}


# ---------------------------------------------------------------------------
# the training step
# ---------------------------------------------------------------------------

def _make_batch(batch: int, seq: int, vocab: int, device: str):
    import torch                                            # noqa: PLC0415
    idx = torch.randint(0, vocab, (batch, seq), device=device)
    tgt = torch.randint(0, vocab, (batch, seq), device=device)
    return idx, tgt


def _causal_mask(seq: int, device: str):
    import torch                                            # noqa: PLC0415
    return torch.triu(torch.full((seq, seq), float("-inf"), device=device),
                      diagonal=1)


def _step(model, optimizer, batch_t, mask, device: str) -> None:
    import torch                                            # noqa: PLC0415
    from torch.nn import functional as F                     # noqa: PLC0415
    idx, tgt = batch_t
    optimizer.zero_grad(set_to_none=True)
    logits = model(idx, mask)
    loss = F.cross_entropy(logits.reshape(-1, logits.size(-1)),
                           tgt.reshape(-1))
    loss.backward()
    optimizer.step()
    if device == "cuda":
        torch.cuda.synchronize()


# ---------------------------------------------------------------------------
# arms
# ---------------------------------------------------------------------------

def run_arm(arm: str, *, model, optimizer, batch_t, mask, device: str,
            steps: int, commit_every: int, sealer: Sealer, store, anchor,
            job_key: bytes, seal_workers: int, staging_root: str | None,
            dcp_dir: str | None, rank: int,
            chunk_bytes: int | None = None) -> dict:
    """Run one arm and return its per-step series plus commit accounting.

    Per-step times are recorded individually, with a flag saying whether a
    commit was in flight when the step ran. That flag is what makes the
    contention factor measurable: without it the mean over all steps mixes
    contended and uncontended steps in a proportion set by the interval,
    and the result would silently be a function of the interval rather than
    of the machine.
    """
    import torch.distributed.checkpoint as dcp               # noqa: PLC0415

    step_ms: list[float] = []
    contended: list[bool] = []
    stalls: list[float] = []
    phase_two: list[float] = []
    snapshot_bytes: list[int] = []
    snapshot_shards: list[int] = []
    commits = 0
    skipped = 0

    plain_pool = None
    plain_futures: list = []
    if arm == "dcp_plain_async":
        from concurrent.futures import ThreadPoolExecutor    # noqa: PLC0415
        plain_pool = ThreadPoolExecutor(max_workers=1)

    # Added 2026-08-07 (plan ../../7-aug.md, item S4). dcp_asyncsave uses
    # PyTorch's OWN dcp.async_save rather than our thread wrapped around
    # dcp.save, so the ladder gains a rung measured against a named artifact
    # instead of against a mechanism we reimplemented. The four arms above are
    # UNTOUCHED on purpose: twelve curve runs and every reported overhead depend
    # on them behaving exactly as they did.
    asyncsave_futures: list = []

    # BOTH SealPoint arms seal through the process pool. Only the async arm
    # used to, which made the synchronous-versus-asynchronous ablation
    # conflate two independent changes: where phase two runs, and whether
    # sealing is parallel. The ablation is supposed to isolate thread
    # placement, so the pool is held constant and the placement is the only
    # thing that differs. The pool is started before the timed region in both,
    # since sealpool.py describes a pool that lives for the whole job.
    sched = None
    pool = None
    if arm in ("sealpoint_async", "sealpoint_sync"):
        pool = SealPool(sealer, workers=seal_workers, job_key=job_key)
        pool.start()
    if arm == "sealpoint_async":
        sched = CommitScheduler(sealer, store, anchor, seal_pool=pool)

    try:
        for i in range(1, steps + 1):
            if sched is not None:
                in_flight = bool(sched.in_flight)
            elif plain_futures:
                in_flight = any(not f.done() for f in plain_futures)
            elif asyncsave_futures:
                in_flight = any(not f.done() for f, _p in asyncsave_futures)
            else:
                in_flight = False
            t0 = time.perf_counter()
            _step(model, optimizer, batch_t, mask, device)
            step_ms.append((time.perf_counter() - t0) * 1000)
            contended.append(in_flight)

            if commit_every <= 0 or i % commit_every != 0:
                continue

            if arm == "train_only":
                continue

            if arm == "dcp_plain_async":
                # Rung 5. Phase one is the same snapshot every arm takes; what
                # differs is that persistence runs on another thread, which is
                # the mechanism the SOTA checkpointing systems rely on. The
                # bytes go to the object store UNSEALED and with no manifest
                # and no anchor append, because that is precisely what those
                # systems do and precisely what this paper adds to.
                out = os.path.join(dcp_dir, f"async-t{i}")
                t1 = time.perf_counter()
                dcp.save(_state_dict(model, optimizer),
                         storage_writer=dcp.FileSystemWriter(out))
                names = sorted(
                    os.path.relpath(os.path.join(r, f), out)
                    for r, _d, fs in os.walk(out) for f in fs)
                blobs = []
                for rel in names:
                    with open(os.path.join(out, rel), "rb") as fh:
                        blobs.append((rel, fh.read()))
                stalls.append((time.perf_counter() - t1) * 1000)
                snapshot_bytes.append(sum(len(b) for _n, b in blobs))
                snapshot_shards.append(len(blobs))

                def _persist(payload=blobs, step_i=i, started=None):
                    t = time.perf_counter()
                    for rel, blob in payload:
                        store.put(f"dcpplain/r{rank}/t{step_i}/{rel}", blob)
                    return (time.perf_counter() - t) * 1000

                plain_futures.append(plain_pool.submit(_persist))
                shutil.rmtree(out, ignore_errors=True)
                commits += 1
                continue

            if arm == "dcp_asyncsave":
                # S4. PyTorch's OWN asynchronous checkpoint path, not ours.
                #
                # dcp.async_save stages the state dictionary and returns a
                # future, writing in the background, so the stall it imposes is
                # the staging copy and the rest is off the training thread. That
                # is the same shape as dcp_plain_async, and the point of running
                # both is that this one is a named artifact a reader can install
                # while the other is a mechanism we implemented. If they differ,
                # the difference is our implementation and belongs in the paper.
                #
                # The bytes stay on local disk here rather than going to the
                # object store, because async_save owns its own write path and
                # interposing an upload would no longer be async_save. So this
                # arm is comparable to dcp_plain_async on STALL, which is the
                # quantity the asynchrony ablation is about, and NOT on total
                # persistence cost. Stated rather than left to be inferred.
                out = os.path.join(dcp_dir, f"asyncsave-t{i}")
                t1 = time.perf_counter()
                ret = dcp.async_save(
                    _state_dict(model, optimizer),
                    storage_writer=dcp.FileSystemWriter(out))
                stalls.append((time.perf_counter() - t1) * 1000)
                # async_save returns EITHER a bare Future OR an
                # AsyncSaveResponse carrying two futures, staging_completion and
                # upload_completion, depending on version and stager. Checked
                # against torch 2.13.0, the instance's version, rather than
                # assumed: taking .result() on the wrong object would raise on
                # the instance after it had started billing. The upload
                # completion is the one that corresponds to phase two, since
                # staging is what the stall above already covers.
                fut = getattr(ret, "upload_completion", ret)
                asyncsave_futures.append((fut, out))
                commits += 1
                continue

            if arm == "dcp_plain":
                # Ladder rung 1: what the training stack does today. No
                # sealing, no manifest, no anchor, and therefore no freshness
                # and no confidentiality once the bytes leave the domain.
                out = os.path.join(dcp_dir, f"t{i}")
                t1 = time.perf_counter()
                dcp.save(_state_dict(model, optimizer),
                         storage_writer=dcp.FileSystemWriter(out))
                stalls.append((time.perf_counter() - t1) * 1000)
                shutil.rmtree(out, ignore_errors=True)
                commits += 1
                continue

            # Both SealPoint arms take the same phase-one snapshot. The
            # difference is only who waits for phase two.
            t1 = time.perf_counter()
            snap, stage = phase_one_snapshot(
                _state_dict(model, optimizer), sealer.job_id,
                sealer.incarnation, i, staging_root=staging_root,
                tag=f"r{rank}", chunk_bytes=chunk_bytes)
            stalls.append((time.perf_counter() - t1) * 1000)
            # The per-rank state size, MEASURED. RQ5 previously had to take
            # this as a parameter; here it is a property of the workload.
            snapshot_bytes.append(sum(len(x) for x in snap.shards))
            snapshot_shards.append(len(snap.shards))

            # Free the staging directory NOW, outside the measured stall.
            #
            # phase_one_snapshot has already read every file into
            # snap.shards, so from this line onward the directory is dead
            # weight: phase two seals the bytes in memory and never reads it
            # back. Holding it until the commit finished is what killed the
            # first 1.5b run with SIGBUS. The async branch used to stash the
            # path on the handle and never remove it at all, so five commits
            # of an 18.07 GiB state left 90 GiB in a 115 GB /dev/shm and the
            # seal pool's shared block could not fault its pages in. At the
            # 124m preset the same leak is 9 GiB and invisible.
            #
            # Removal is unlink-only on tmpfs, so it costs milliseconds, and
            # it sits after the stall sample so it cannot flatter the stall.
            shutil.rmtree(stage, ignore_errors=True)

            if arm == "sealpoint_sync":
                from ..pipeline import commit as _commit     # noqa: PLC0415
                t2 = time.perf_counter()
                _commit(sealer, store, anchor, step=i, shards=snap.shards,
                        layout=snap.layout, seal_pool=pool)
                phase_two.append((time.perf_counter() - t2) * 1000)
                commits += 1
            else:
                try:
                    t2 = time.perf_counter()
                    handle = sched.submit(snap)
                    handle._submitted_at = t2               # noqa: SLF001
                    commits += 1
                except CommitInFlight:
                    # Counted, never hidden: it means the interval is shorter
                    # than a commit and the cadence is not sustainable.
                    skipped += 1

        if sched is not None:
            t3 = time.perf_counter()
            sched.drain(timeout=3600)
            phase_two.append((time.perf_counter() - t3) * 1000)
        for fut in plain_futures:
            phase_two.append(fut.result())
        # S4's drain. Timed the same way the other arms' phase two is: from the
        # end of the step loop until the background work completes. The same
        # whole-drain conditions apply that Section 8 states for the sealed arm,
        # M1 and M1b: this is only a whole phase two if the last commit began at
        # the final step, which the exact-step-multiple rule enforces.
        for fut, path in asyncsave_futures:
            t3 = time.perf_counter()
            fut.result()
            phase_two.append((time.perf_counter() - t3) * 1000)
            shutil.rmtree(path, ignore_errors=True)
    finally:
        if pool is not None:
            pool.close()
        if plain_pool is not None:
            plain_pool.shutdown(wait=True)

    return {
        "arm": arm,
        "steps": steps,
        "commit_every_steps": commit_every,
        "commits": commits,
        "skipped_in_flight": skipped,
        "step_ms": step_ms,
        "step_contended": contended,
        "stall_ms": stalls,
        "phase_two_ms": phase_two,
        "snapshot_bytes": snapshot_bytes,
        "snapshot_shard_counts": snapshot_shards,
    }


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------

def analyse(arms: dict, interval_s_measured: float,
            derive_intervals_s: list[float],
            caveats: list[str]) -> dict:
    """Turn the arms into the overhead model, and say which part is derived."""
    base = arms.get("train_only", {})
    b_all = base.get("step_ms") or []
    b = statistics.fmean(b_all) if b_all else None

    out: dict = {
        "baseline_step_ms": b,
        "interval_s_measured": interval_s_measured,
        "arms": {},
    }

    for name, a in arms.items():
        steps = a.get("step_ms") or []
        cont = [t for t, c in zip(steps, a.get("step_contended") or [])
                if c]
        unc = [t for t, c in zip(steps, a.get("step_contended") or [])
               if not c]
        mean_all = statistics.fmean(steps) if steps else None
        entry = {
            "n_steps": len(steps),
            "mean_step_ms": mean_all,
            "mean_step_uncontended_ms": (statistics.fmean(unc) if unc
                                         else None),
            "mean_step_contended_ms": (statistics.fmean(cont) if cont
                                       else None),
            "n_contended_steps": len(cont),
            "commits": a.get("commits"),
            "skipped_in_flight": a.get("skipped_in_flight"),
            "stall_ms_mean": (statistics.fmean(a["stall_ms"])
                              if a.get("stall_ms") else None),
            "phase_two_ms_mean": (statistics.fmean(a["phase_two_ms"])
                                  if a.get("phase_two_ms") else None),
            "snapshot_bytes_measured": (a["snapshot_bytes"][0]
                                        if a.get("snapshot_bytes") else None),
            "snapshot_gib_measured": (
                a["snapshot_bytes"][0] / (1024 ** 3)
                if a.get("snapshot_bytes") else None),
            "snapshot_shards": (a["snapshot_shard_counts"][0]
                                if a.get("snapshot_shard_counts") else None),
        }
        # End-to-end overhead at the interval that was actually run. This is
        # the cross-check on the derived model, not the headline: the headline
        # interval is five minutes and running it directly costs hours.
        if b and mean_all is not None and name != "train_only":
            entry["measured_overhead_pct_at_run_interval"] = (
                100.0 * (mean_all - b) / b)
        # Contention factor f. Only meaningful for the async arm, where
        # training and phase two genuinely run at the same time.
        #
        # WITHHELD on a cadence that cannot produce a representative sample,
        # and this guard is not hypothetical: a run with --commit-every 3
        # against a 24.7 s commit had a commit permanently in flight, so its
        # three contended steps were sampled while the training loop competed
        # with a seal pool that never went idle. One of the three took 1933 ms
        # and f came out 12.56, against 1.33 from a run of the same
        # configuration with 626 contended steps. The DERIVED overhead curve is
        # built from f, so reporting f while withholding the measured overhead
        # replaced a withheld number with a derived number resting on exactly
        # the same broken samples. Refusing a derived quantity has to mean
        # refusing its inputs.
        if b and cont:
            f = statistics.fmean(cont) / b
            skipped = a.get("skipped_in_flight") or 0
            why = None
            if skipped > 0:
                why = (f"{skipped} commit(s) were skipped because the previous "
                       f"one was still in flight, so the contended steps were "
                       f"sampled under permanent contention rather than at the "
                       f"requested cadence")
            elif len(cont) < MIN_CONTENDED_STEPS:
                why = (f"only {len(cont)} contended step(s) were sampled, "
                       f"below the {MIN_CONTENDED_STEPS} this bench requires "
                       f"to average one")
            if why is None:
                entry["contention_factor"] = f
            else:
                entry["contention_factor"] = None
                entry["contention_factor_withheld_because"] = why
                entry["contention_factor_unreliable_value"] = f
        out["arms"][name] = entry

    # ---- the derived interval curve ----
    asy = out["arms"].get("sealpoint_async", {})
    syn = out["arms"].get("sealpoint_sync", {})
    plain = out["arms"].get("dcp_plain", {})
    s_async = asy.get("stall_ms_mean")
    c_async = asy.get("phase_two_ms_mean")
    f = asy.get("contention_factor")
    s_sync = syn.get("stall_ms_mean")
    c_sync = syn.get("phase_two_ms_mean")
    s_plain = plain.get("stall_ms_mean")

    curve = {
        "_warning": ("DERIVED, NOT MEASURED. Each row applies the model "
                     "overhead(I) = (stall + phase_two*(f-1))/I for the "
                     "async arm and (stall + phase_two)/I for the "
                     "synchronous arm, to a measured stall, a measured "
                     "phase-two duration, and a measured contention factor. "
                     "Never report a derived row as a measurement."),
        "model_async": "(stall_ms + phase_two_ms * (f - 1)) / interval",
        "model_sync": "(stall_ms + phase_two_ms) / interval",
        "model_dcp_plain": "stall_ms / interval",
        "inputs": {"stall_async_ms": s_async, "phase_two_async_ms": c_async,
                   "contention_factor": f, "stall_sync_ms": s_sync,
                   "phase_two_sync_ms": c_sync,
                   "stall_dcp_plain_ms": s_plain},
        "rows": [],
    }
    if f is not None and s_async is not None and c_async is not None:
        for iv in derive_intervals_s:
            ms = iv * 1000.0
            row = {
                "interval_s": iv,
                "async_overhead_pct": 100.0 * (s_async + c_async * (f - 1.0))
                / ms,
            }
            if s_sync is not None and c_sync is not None:
                row["sync_overhead_pct"] = 100.0 * (s_sync + c_sync) / ms
            if s_plain is not None:
                row["dcp_plain_overhead_pct"] = 100.0 * s_plain / ms
            curve["rows"].append(row)
        # The question RQ1 actually asks, answered against the model rather
        # than left to the reader to compute.
        target = 3.0
        num = s_async + c_async * (f - 1.0)
        curve["interval_s_for_3pct_async"] = (
            (num / (target / 100.0)) / 1000.0 if num > 0 else 0.0)
        if s_sync is not None and c_sync is not None:
            curve["interval_s_for_3pct_sync"] = (
                ((s_sync + c_sync) / (target / 100.0)) / 1000.0)
    else:
        caveats.append(
            "No derived interval curve: the async arm did not produce a "
            "stall, a phase-two duration, and at least one contended step, "
            "so the model has no measured inputs. Run more steps or a "
            "shorter interval so at least one commit overlaps training.")

    out["derived_interval_curve"] = curve

    # The price of the security properties, isolated. Both arms take the same
    # snapshot on the same workload and move persistence off the training
    # thread; the only difference is that one seals, digests, builds a
    # manifest, and anchors it. So the delta is what confidentiality and
    # freshness cost, with everything else held equal. That subtraction is the
    # comparison the evaluation exists to make, and computing it here means it
    # is derived from one run rather than from two numbers a reader has to
    # find in different tables.
    sota = out["arms"].get("dcp_plain_async", {})
    if sota and asy:
        s_sota = sota.get("stall_ms_mean")
        c_sota = sota.get("phase_two_ms_mean")
        f_sota = sota.get("contention_factor")
        price = {
            "_what": ("cost of confidentiality and freshness: sealpoint_async "
                      "minus dcp_plain_async, same workload, same snapshot, "
                      "both persisting off the training thread"),
            "stall_delta_ms": ((s_async - s_sota)
                               if None not in (s_async, s_sota) else None),
            "phase_two_delta_ms": ((c_async - c_sota)
                                   if None not in (c_async, c_sota) else None),
            "contention_factor_sota": f_sota,
            "contention_factor_sealpoint": f,
        }
        if None not in (s_async, s_sota, c_async, c_sota, f, f_sota):
            num_sp = s_async + c_async * (f - 1.0)
            num_sota = s_sota + c_sota * (f_sota - 1.0)
            price["overhead_numerator_ms_sealpoint"] = num_sp
            price["overhead_numerator_ms_sota"] = num_sota
            price["overhead_ratio_sealpoint_over_sota"] = (
                num_sp / num_sota if num_sota > 0 else None)
            for iv in derive_intervals_s:
                price.setdefault("rows", []).append({
                    "interval_s": iv,
                    "sota_overhead_pct": 100.0 * num_sota / (iv * 1000.0),
                    "sealpoint_overhead_pct": 100.0 * num_sp / (iv * 1000.0),
                    "extra_points": 100.0 * (num_sp - num_sota) / (iv * 1000.0),
                })
        out["security_price"] = price

    if asy.get("skipped_in_flight") and asy["skipped_in_flight"] > 0:
        caveats.append(
            f"async arm skipped {asy['skipped_in_flight']} commit(s) because "
            f"the previous one was still in flight. The run interval is "
            f"shorter than a commit, so the MEASURED overhead at the run "
            f"interval understates the requested cadence. The derived curve "
            f"is unaffected, because it is built from per-commit costs rather "
            f"than from the cadence.")
    return out


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="RQ1 steady-state overhead against a real FSDP job")
    ap.add_argument("--preset", default="tiny", choices=sorted(PRESETS),
                    help="model size (default tiny, for pre-flight only)")
    ap.add_argument("--seq", type=int, default=512)
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--steps", type=int, default=40,
                    help="training steps per arm")
    ap.add_argument("--commit-every", type=int, default=10,
                    help="commit every N steps")
    ap.add_argument("--warmup", type=int, default=3,
                    help="untimed steps before each arm")
    ap.add_argument("--derive-intervals", default="60,300,900,3000",
                    help="seconds; intervals to DERIVE overhead for "
                         "(default includes the paper's 300 s target)")
    ap.add_argument("--arms",
                    default="train_only,dcp_plain,dcp_plain_async,"
                            "sealpoint_sync,sealpoint_async")
    ap.add_argument("--sharding", default="full_shard",
                    choices=["full_shard", "shard_grad_op"],
                    help="FSDP sharding strategy. full_shard is ZeRO-3 and "
                         "all-gathers parameters twice per step, which on this "
                         "platform crosses the network; shard_grad_op is "
                         "ZeRO-2, keeps parameters resident, and still shards "
                         "the optimizer state that dominates the checkpoint")
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    # A free-form string rather than a choice of two, because dcp.async_save
    # REFUSES to run without a CPU backend in the process group: it asserts
    # "A CPU backend must be enabled for async save; try initializing process
    # group with 'cpu:gloo,cuda:nccl'". That is a requirement of the library
    # under test, discovered by running it rather than from its documentation,
    # so the S4 rung is launched with the device-qualified spec and the curve
    # runs keep plain nccl. The value is recorded in every result's config, so a
    # reader can always see which process group produced a number.
    ap.add_argument("--backend", default="nccl",
                   help="nccl, gloo, or a device-qualified spec such as "
                        "cpu:gloo,cuda:nccl (required by dcp.async_save)")
    ap.add_argument("--seal-workers", type=int, default=0,
                    help="sealing process-pool workers (0 = cpu_count-2)")
    ap.add_argument("--job-id", default="sealpoint-fsdp")
    ap.add_argument("--epoch", type=int, default=0)
    ap.add_argument("--incarnation", type=int, default=0)
    ap.add_argument("--staging-root", default=None)
    ap.add_argument("--chunk-mib", type=int, default=0,
                    help="cap one shard's plaintext at this many MiB; 0 uses "
                         "storage.DEFAULT_CHUNK_BYTES (1024 MiB). Lower it to "
                         "exercise chunking on a state small enough to run on "
                         "a CPU, which is far cheaper than growing the state "
                         "until a DCP file crosses the AEAD limit.")
    # store and anchor, same flags as the other instance benches
    ap.add_argument("--gcs-bucket")
    ap.add_argument("--gcs-project")
    ap.add_argument("--gcs-prefix", default="fsdp/")
    ap.add_argument("--retry-deadline", type=float, default=30.0)
    ap.add_argument("--local-store-dir")
    ap.add_argument("--anchor", default="local")
    ap.add_argument("--anchor-path", default="/tmp/sealpoint_fsdp_ledger")
    ap.add_argument("--nccl-timeout-s", type=float, default=3600.0,
                    help="collective watchdog timeout. PyTorch's default is "
                         "600 s and it ABORTS the job when exceeded. RAISING "
                         "THIS IS USUALLY THE WRONG FIX and it was the wrong "
                         "fix here: cross-node NCCL on this platform measures "
                         "about 9 MiB/s against a 25 Gbps link "
                         "(results_raw/nccl_collective_rate_gcp.json), so a "
                         "multi-gigabyte collective genuinely needs longer "
                         "than 600 s and raising the timeout only converted a "
                         "loud 10-minute failure into a silent 48-minute one. "
                         "Measure the collective before touching this")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    import torch                                            # noqa: PLC0415
    import torch.distributed as dist                         # noqa: PLC0415
    from datetime import timedelta                            # noqa: PLC0415

    dist.init_process_group(
        backend=args.backend,
        timeout=timedelta(seconds=args.nccl_timeout_s))
    rank = dist.get_rank()
    world = dist.get_world_size()
    if args.device == "cuda":
        torch.cuda.set_device(rank % max(1, torch.cuda.device_count()))

    caveats: list[str] = []
    hidden, layers, heads, vocab = PRESETS[args.preset]
    seal_workers = args.seal_workers or max(1, (os.cpu_count() or 2) - 2)

    store, store_label, store_repr = _build_store(args, caveats)
    anchor = _cc_build_anchor(args, caveats)
    job_key = bench_job_key(args.job_id)
    # Take the commit epoch FROM THE LEDGER, not from a default.
    #
    # A live CCF anchor refuses an append whose epoch is behind its own max,
    # with "commit epoch 0 is behind the ledger max 1". This bench defaulted
    # `--epoch 0` and so failed at its first commit the moment anything else
    # had opened an epoch on the same ledger, which on 2026-07-31 was a
    # re-admission drill run against the same anchor minutes earlier. The
    # same defect was found and fixed in bench/cloud_commit.py before it
    # could cost a run; this file was written afterwards and did not inherit
    # the fix. An explicit --epoch still wins, for reproducing an old run.
    commit_epoch = args.epoch
    if commit_epoch == 0:
        hinted = anchor.latest_epoch_hint()
        if hinted > 0:
            commit_epoch = hinted
            caveats.append(
                f"Commit epoch taken from the ledger as {commit_epoch} rather "
                f"than the default 0, because the anchor already holds that "
                f"epoch. Pass --epoch to override.")
    sealer = Sealer(job_key, args.job_id, epoch=commit_epoch,
                    incarnation=args.incarnation)

    model, block_cls = _build_model(hidden, layers, heads, vocab, args.seq)
    n_params = sum(p.numel() for p in model.parameters())
    model = _wrap_fsdp(model, block_cls, args.device, rank, args.sharding)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-4)

    batch_t = _make_batch(args.batch, args.seq, vocab, args.device)
    mask = _causal_mask(args.seq, args.device)

    # Warm up once for the whole run: allocator, autotuning, and the first
    # optimizer step that materializes Adam state. A first-ever step counted
    # into an arm would show up as that arm's overhead.
    for _ in range(args.warmup):
        _step(model, optimizer, batch_t, mask, args.device)

    # Per rank, for the same reason phase_one_snapshot takes a tag: two ranks
    # sharing one output directory race on the rmtree between commits.
    dcp_dir = os.path.join(args.staging_root or "/tmp",
                           f"sealpoint-dcp-plain-r{rank}")
    os.makedirs(dcp_dir, exist_ok=True)

    # None means "the shipped default", which is what a headline run must use.
    chunk_bytes = (args.chunk_mib * MIB) if args.chunk_mib > 0 else None

    # Refuse a run that cannot fit its own staging in tmpfs, rather than
    # dying of SIGBUS forty minutes in.
    #
    # Peak /dev/shm demand is about twice the per-rank state: the staging
    # directory phase one writes, plus the shared block the seal pool fills
    # during phase two, and the next phase one can begin while the previous
    # commit still holds its block. tmpfs allocates lazily, so an oversized
    # SharedMemory create SUCCEEDS and the failure arrives later as a bus
    # error on a page fault, with a traceback that names neither tmpfs nor
    # the size. The first 1.5b run died exactly that way.
    _shm_root = (args.staging_root or "/dev/shm")
    if os.path.isdir(_shm_root):
        _st = os.statvfs(_shm_root)
        free = _st.f_bavail * _st.f_frsize
        need = int(2.5 * n_params * BYTES_PER_PARAM_FP32_ADAM_CHECKPOINTED
                   / world)
        if free < need:
            raise SystemExit(
                "REFUSING to start: {} has {:.1f} GiB free but this run "
                "needs about {:.1f} GiB there (2.5x the {:.1f} GiB per-rank "
                "state, for the staging directory plus the seal pool's "
                "shared block). Raise it with: sudo mount -o "
                "remount,size={:.0f}G {}".format(
                    _shm_root, free / 1024 ** 3, need / 1024 ** 3,
                    n_params * BYTES_PER_PARAM_FP32_ADAM_CHECKPOINTED
                    / world / 1024 ** 3,
                    (need / 1024 ** 3) * 1.2, _shm_root))
        print("staging {}: {:.1f} GiB free, run needs about {:.1f} GiB"
              .format(_shm_root, free / 1024 ** 3, need / 1024 ** 3))

    arms: dict = {}
    # Refuse an arm name run_arm() does not implement. Every dispatch in
    # run_arm() is an `if arm == ...` with no else, so a typo does not fail:
    # it falls through every branch, commits nothing, and returns a
    # train_only-shaped result recorded under the misspelled name. That is a
    # plausible wrong number, which is the failure mode this project treats as
    # worse than a crash, and it would be discovered only after the instance
    # had billed for it.
    _known = {"train_only", "dcp_plain", "dcp_plain_async", "dcp_asyncsave",
              "sealpoint_sync", "sealpoint_async"}
    _asked = [a for a in args.arms.split(",") if a.strip()]
    _unknown = [a for a in _asked if a not in _known]
    if _unknown:
        raise SystemExit(
            "REFUSING to start: no such arm {}. Known arms are {}. An "
            "unrecognised arm would run no commits and report a train_only "
            "result under its name.".format(_unknown, sorted(_known)))
    for arm in _asked:
        dist.barrier()
        arms[arm] = run_arm(
            arm, model=model, optimizer=optimizer, batch_t=batch_t, mask=mask,
            device=args.device, steps=args.steps,
            commit_every=(0 if arm == "train_only" else args.commit_every),
            sealer=sealer, store=store, anchor=anchor, job_key=job_key,
            seal_workers=seal_workers, staging_root=args.staging_root,
            dcp_dir=dcp_dir, rank=rank, chunk_bytes=chunk_bytes)
    shutil.rmtree(dcp_dir, ignore_errors=True)

    interval_s = (statistics.fmean(arms["train_only"]["step_ms"])
                  * args.commit_every / 1000.0) if "train_only" in arms else 0.0
    derive = [float(x) for x in args.derive_intervals.split(",") if x.strip()]
    analysis = analyse(arms, interval_s, derive, caveats)

    # Per-rank state size, MEASURED rather than configured. This is the
    # quantity RQ5 previously had to take as a parameter.
    per_rank_state_bytes = n_params * BYTES_PER_PARAM_FP32_ADAM_CHECKPOINTED / world

    if args.preset == "tiny":
        caveats.append(
            "Preset 'tiny' is a code-path pre-flight, NOT a paper "
            "configuration. Its parameter count and state size are far below "
            "the 1.5B and 3B the evaluation describes, so no overhead number "
            "from it may be reported.")
    if world < 2:
        caveats.append(
            "world_size is 1, so FSDP sharded nothing and the per-rank state "
            "is the whole model. The evaluation's testbed is two instances; a "
            "single-rank run is a smoke test.")
    if args.device != "cuda":
        caveats.append(
            "Ran on CPU. The training step is not a GPU step, so the baseline "
            "is wrong in a way that makes overhead look SMALLER than it is: "
            "the sealing pool competes with training for the same cores.")
    if args.sharding == "shard_grad_op":
        caveats.append(
            "FSDP ran SHARD_GRAD_OP (ZeRO-2), so parameters are resident on "
            "every rank and only the optimizer state and gradients are "
            "sharded. The per-rank CHECKPOINT is therefore parameters plus a "
            "sharded optimizer state, which is what the measured snapshot "
            "bytes report. FULL_SHARD was measured at about 87 s per step for "
            "1.5B parameters on this platform, where every collective crosses "
            "a 25 Gbps link, which is a finding about the platform and the "
            "reason this run uses ZeRO-2.")
    caveats.append(
        f"Collective watchdog timeout raised to {args.nccl_timeout_s:.0f} s "
        f"from PyTorch's 600 s default. A run of this benchmark ABORTED at the "
        f"default with an _ALLGATHER_BASE that waited 600 s. That was first "
        f"attributed to the checkpoint upload starving the collective, and "
        f"that attribution is WITHDRAWN: cross-node NCCL here measures about "
        f"9 MiB/s against a 25 Gbps link with no checkpoint traffic present "
        f"at all (results_raw/nccl_collective_rate_gcp.json), which explains "
        f"the timeout on its own. No upload-versus-collective contention has "
        f"been measured. At world size 1 this note does not apply, because "
        f"there are no cross-node collectives.")
    caveats.append(
        "Overhead is the training-throughput penalty. It is NOT stall divided "
        "by interval, which can be made arbitrarily small by lengthening the "
        "interval and would measure the interval rather than the system.")

    data = {
        "config": {
            "preset": args.preset, "hidden": hidden, "layers": layers,
            "heads": heads, "vocab": vocab, "seq": args.seq,
            "batch": args.batch, "steps_per_arm": args.steps,
            "commit_every_steps": args.commit_every, "warmup": args.warmup,
            "arms": args.arms, "device": args.device, "backend": args.backend,
            "seal_workers": seal_workers, "world_size": world,
            "sharding_strategy": args.sharding,
            "nccl_timeout_s": args.nccl_timeout_s,
            "parameters_total": n_params,
            "bytes_per_param_assumed": BYTES_PER_PARAM_FP32_ADAM_CHECKPOINTED,
            "per_rank_state_bytes_expected": per_rank_state_bytes,
            "per_rank_state_gib_expected": per_rank_state_bytes / (1024 ** 3),
            "store": store_label, "store_repr": store_repr,
            "anchor_realization": type(anchor).__name__,
            "commit_epoch": commit_epoch,
            "commit_epoch_requested": args.epoch,
            "aead_max_shard_bytes": AEAD_MAX_SHARD_BYTES,
            # Recorded because a shard count only means something next to the
            # size that produced it, and because a run with a lowered chunk
            # size is a chunking exercise rather than a headline measurement.
            "chunk_bytes": chunk_bytes or DEFAULT_CHUNK_BYTES,
            "chunk_bytes_default": chunk_bytes is None,
        },
        "provenance": {
            "sealpoint_version": __version__,
            "git_commit": _git_commit(),
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                          time.gmtime()),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "rank": rank,
            "hostname": platform.node(),
            "gcp": _gcp_metadata(1.0),
            "gpu": _gpu_provenance(),
        },
        "arms_raw": arms,
        "analysis": analysis,
        "caveats": caveats,
    }

    # The rank goes into the filename ALWAYS, including when --out was given
    # explicitly. Every rank writes its own per-step series, so a shared path
    # means each rank overwrites the previous one and the run silently keeps
    # only whichever finished last.
    if args.out:
        base, ext = os.path.splitext(args.out)
        out = f"{base}_rank{rank}{ext or '.json'}"
    else:
        out = f"results_raw/fsdp_overhead_rank{rank}.json"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"rank {rank}: wrote {out}")

    # PRINT THE REPORT ONLY ONCE THE DATA IS ON DISK. The order here is
    # load-bearing and it used to be the other way round.
    #
    # _print_report formats whatever arms the run happened to produce, and its
    # column set is written for the full arm list. An arm combination it does
    # not expect can raise inside a format spec or a subscript, and because the
    # report ran BEFORE the write, that exception propagated out of main() and
    # took the whole run's data with it. Hours of H100 time would be discarded
    # because a column could not be rendered, and the failure would look like a
    # crashed benchmark rather than a cosmetic bug.
    #
    # The report is a convenience. The JSON is the record. So the record lands
    # first, and the except carries the same argument one step further: a report
    # that cannot render is still not a reason to lose a completed run. It says
    # loudly where the real data is, because a traceback at the end of a long
    # run reads like total failure and the reader needs to know it is not.
    if rank == 0:
        try:
            _print_report(data)
        except Exception as exc:                       # noqa: BLE001
            traceback.print_exc()
            print(f"\nThe REPORT failed to render ({exc!r}). The RUN DID NOT "
                  f"FAIL: {out} is written and complete. Read the JSON, and "
                  f"fix the formatting separately.")

    dist.barrier()
    dist.destroy_process_group()
    return 0


def _print_report(data: dict) -> None:
    c, a = data["config"], data["analysis"]
    print("\nSealPoint RQ1 steady-state overhead, FSDP")
    print(f"preset {c['preset']}: {c['parameters_total']:,} params "
          f"({c['parameters_total']/1e9:.3f}B), "
          f"{c['layers']}L x {c['hidden']}d, world {c['world_size']}, "
          f"{c['device']}")
    print(f"expected per-rank state: "
          f"{c['per_rank_state_gib_expected']:.3f} GiB "
          f"at {c['bytes_per_param_assumed']} bytes/param")
    print(f"store {c['store']}  anchor {c['anchor_realization']}")
    # Both of these are None on a run with no train_only arm: `analyse` sets
    # baseline_step_ms from that arm's steps and leaves it None when there are
    # none. Formatting None with :.2f raises, which is how the report used to
    # take a completed run down with it. The per-arm cells below were already
    # defensive; this header line was not.
    def _num(v, p=2):
        return f"{v:.{p}f}" if isinstance(v, (int, float)) else "n/a"

    iv = a.get("interval_s_measured")
    print(f"\nbaseline step: {_num(a.get('baseline_step_ms'))} ms   "
          f"run interval: {_num(iv, 3)} s"
          + (f" ({iv * 1000:.0f} ms)" if isinstance(iv, (int, float)) else "")
          + ("" if a.get("baseline_step_ms") is not None
             else "   [no train_only arm, so there is no baseline]"))
    print(f"\n{'arm':<18}{'step ms':>10}{'contended':>11}{'f':>7}"
          f"{'stall ms':>11}{'phase2 ms':>11}{'ovh% @run':>11}")
    for name, e in a["arms"].items():
        def g(k, w=10, p=2):
            v = e.get(k)
            return f"{v:>{w}.{p}f}" if isinstance(v, (int, float)) else \
                f"{'-':>{w}}"
        print(f"{name:<18}{g('mean_step_ms')}"
              f"{g('mean_step_contended_ms', 11)}{g('contention_factor', 7)}"
              f"{g('stall_ms_mean', 11)}{g('phase_two_ms_mean', 11)}"
              f"{g('measured_overhead_pct_at_run_interval', 11)}")
    cur = a.get("derived_interval_curve", {})
    if cur.get("rows"):
        print(f"\nDERIVED overhead by interval (not measured):")
        print(f"{'interval':>10}{'async %':>10}{'sync %':>10}{'dcp %':>10}")
        for r in cur["rows"]:
            def h(k):
                v = r.get(k)
                return f"{v:>10.3f}" if isinstance(v, (int, float)) else \
                    f"{'-':>10}"
            print(f"{r['interval_s']:>9.0f}s{h('async_overhead_pct')}"
                  f"{h('sync_overhead_pct')}{h('dcp_plain_overhead_pct')}")
        if "interval_s_for_3pct_async" in cur:
            print(f"\ninterval at which ASYNC overhead reaches 3%: "
                  f"{cur['interval_s_for_3pct_async']:.0f} s")
        if "interval_s_for_3pct_sync" in cur:
            print(f"interval at which SYNC overhead reaches 3%:  "
                  f"{cur['interval_s_for_3pct_sync']:.0f} s")
    print("\ncaveats:")
    for cv in data["caveats"]:
        print(f"  - {cv}")


if __name__ == "__main__":
    raise SystemExit(main())
