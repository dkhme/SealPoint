#!/usr/bin/env python3
"""Recover a sealed commit and RESUME TRAINING from it.

Why this benchmark exists. Everything else in this artifact proves that bytes
survive: `recover_check.py` shows a commit reassembles byte-exactly, and the
adversarial harness shows a stale one is refused. Neither shows that a training
job continues from a recovered commit, which is the only thing a practitioner
actually wants to know, and its absence was the largest hole in the evaluation.

The design point is the CONTROL. "Loss after recovery looks reasonable" is not
evidence, because a freshly initialised model also produces a loss. So this runs
three trajectories over the SAME batches:

  live       train `pre` steps, commit, then keep training `post` steps
             from the model that never stopped. This is the reference.
  recovered  build a NEW model and optimizer, recover the commit into them,
             then train the same `post` batches.
  fresh      build a NEW model and optimizer and train the same `post` batches
             WITHOUT recovering. This is the control that gives the comparison
             meaning.

If recovery is faithful, `recovered` tracks `live` and `fresh` does not. Reporting
the third trajectory is what turns a plausible-looking number into a claim, and it
costs one extra model.

Batches are drawn from a seeded generator so all three see identical data in
identical order. Without that, the comparison measures the data sampler rather
than the checkpoint.

The optimizer state is not optional here for the same reason it is not optional
in the commit path: resuming Adam with zeroed moments produces a visible loss
spike that would show up as a recovery defect, so a benchmark that restored only
weights would either miss a real bug or invent one.

Usage (single rank, which is what the paper's testbed supports):
    torchrun --nnodes=1 --nproc_per_node=1 -m sealpoint.bench.resume_train \\
        --preset 124m --pre-steps 60 --post-steps 20 \\
        --gcs-bucket ... --gcs-project ... --gcs-prefix resume/ \\
        --anchor ~/anchor.json --job-id sealpoint-resume --out out.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import time

import torch
import torch.distributed as dist

from .fsdp_overhead import (  # noqa: F401
    _build_model, _causal_mask, _cc_build_anchor, _build_store, _state_dict,
    _step, _wrap_fsdp, PRESETS, bench_job_key,
)
from ..crypto import Sealer
from ..storage import load_sealed, load_sealed_group, save_sealed


def _seeded_batch(batch: int, seq: int, vocab: int, device: str, seed: int):
    """One batch, reproducible across processes and across model instances."""
    g = torch.Generator(device="cpu").manual_seed(seed)
    idx = torch.randint(0, vocab, (batch, seq), generator=g)
    tgt = torch.randint(0, vocab, (batch, seq), generator=g)
    return idx.to(device), tgt.to(device)


def _loss_of(model, batch_t, mask, device) -> float:
    """One forward pass, no optimizer step, so the model is not disturbed."""
    idx, tgt = batch_t
    model.eval()
    with torch.no_grad():
        logits = model(idx, mask)
        loss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, logits.size(-1)), tgt.reshape(-1))
    model.train()
    return float(loss.item())


def _train_steps(model, optimizer, mask, device, seq, batch, vocab,
                 first_seed: int, n: int) -> tuple[list[float], list[float]]:
    """Train n steps on the seeded batch sequence. Returns losses and step ms."""
    losses, step_ms = [], []
    for i in range(n):
        bt = _seeded_batch(batch, seq, vocab, device, first_seed + i)
        losses.append(_loss_of(model, bt, mask, device))
        t0 = time.perf_counter()
        _step(model, optimizer, bt, mask, device)
        step_ms.append((time.perf_counter() - t0) * 1000)
    return losses, step_ms


def _fresh(hidden, layers, heads, vocab, seq, device, sharding, rank,
           init_seed: int):
    torch.manual_seed(init_seed)
    m, blk = _build_model(hidden, layers, heads, vocab, seq)
    m = _wrap_fsdp(m, blk, device, rank, sharding)
    return m, torch.optim.AdamW(m.parameters(), lr=1e-4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--preset", default="124m")
    ap.add_argument("--seq", type=int, default=512)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--pre-steps", type=int, default=60)
    ap.add_argument("--post-steps", type=int, default=20)
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--backend", default="nccl")
    ap.add_argument("--sharding", default="shard_grad_op")
    ap.add_argument("--gcs-bucket", default=None)
    ap.add_argument("--gcs-project", default=None)
    ap.add_argument("--gcs-prefix", default="resume/")
    ap.add_argument("--store", default="gcs")
    ap.add_argument("--local-store-dir", default="/tmp/sealpoint_resume_store")
    ap.add_argument("--retry-deadline", type=float, default=30.0)
    ap.add_argument("--anchor", default="local")
    ap.add_argument("--anchor-path", default="/tmp/sealpoint_resume_ledger")
    ap.add_argument("--job-id", default="sealpoint-resume")
    ap.add_argument("--epoch", type=int, default=0)
    ap.add_argument("--incarnation", type=int, default=0)
    ap.add_argument("--staging-root", default="/dev/shm/sealpoint-staging")
    ap.add_argument("--chunk-mib", type=int, default=None)
    ap.add_argument("--out", default="resume_train.json")
    # S6. Splitting this bench across two processes at DIFFERENT world sizes is
    # the only way to make DCP perform load-time re-sharding for real. In one
    # process the reading world size always equals the writing one, which is the
    # degenerate case the original caveat named.
    #   save: train, commit, record the live trajectory, write the handoff.
    #   load: read the handoff, recover that commit at whatever world size this
    #         process was launched with, replay the same batches.
    #   both: the original single-process flow, unchanged.
    ap.add_argument("--phase", choices=["both", "save", "load"], default="both")
    ap.add_argument("--handoff", default=None,
                   help="JSON carrying what phase load needs from phase save. "
                        "Contains no key material: the job key is derived from "
                        "the job id by bench_job_key, so only the id travels.")
    args = ap.parse_args()

    if args.phase in ("save", "load") and not args.handoff:
        print("REFUSING: --phase save and --phase load both need --handoff PATH")
        return 1
    if args.phase == "save" and args.handoff and os.path.exists(args.handoff):
        print(f"REFUSING to overwrite handoff {args.handoff}")
        return 1

    if not dist.is_initialized():
        dist.init_process_group(backend=args.backend)
    rank = dist.get_rank()
    world = dist.get_world_size()

    # Rank-suffix the report, matching fsdp_overhead.py. Before the phase split
    # this bench only ever ran at world size 1, so a bare --out was unambiguous;
    # phase load runs at world size 2 and every rank reaches the write, so a
    # bare path would have had two ranks racing on one file and the
    # already-exists guard firing on whichever lost.
    _base, _ext = os.path.splitext(args.out)
    args.out = f"{_base}_rank{rank}{_ext or '.json'}"
    if os.path.exists(args.out):
        print(f"REFUSING to overwrite {args.out}")
        return 1
    if args.device == "cuda":
        torch.cuda.set_device(rank % max(1, torch.cuda.device_count()))

    # PRESETS maps a name to a 4-TUPLE, not to a dict; see fsdp_overhead.py.
    # This read it as a dict and would have raised TypeError on the first line
    # of every run.
    hidden, layers, heads, vocab = PRESETS[args.preset]
    caveats: list[str] = []
    store, store_label, store_repr = _build_store(args, caveats)
    anchor = _cc_build_anchor(args, caveats)
    job_key = bench_job_key(args.job_id)

    commit_epoch = args.epoch
    if commit_epoch == 0:
        hinted = anchor.latest_epoch_hint()
        if hinted > 0:
            commit_epoch = hinted
    sealer = Sealer(job_key, args.job_id, epoch=commit_epoch,
                    incarnation=args.incarnation)

    mask = _causal_mask(args.seq, args.device)
    chunk_bytes = (args.chunk_mib * 1024 ** 2) if args.chunk_mib else None
    INIT_SEED, DATA_SEED = 1234, 900000

    # ---- phase load: adopt the saving side's parameters, do not re-derive ---
    # A mismatch here would be silent and would look like a re-sharding defect,
    # so the values that must agree are taken from the handoff and the ones that
    # cannot be taken are checked against it.
    hand = None
    if args.phase == "load":
        with open(args.handoff) as fh:
            hand = json.load(fh)
        for key, mine in (("job_id", args.job_id), ("preset", args.preset),
                          ("seq", args.seq), ("batch", args.batch),
                          ("pre_steps", args.pre_steps),
                          ("post_steps", args.post_steps)):
            if hand.get(key) != mine:
                print(f"REFUSING: {key} is {mine!r} here and "
                      f"{hand.get(key)!r} in the handoff. Phase load must "
                      "replay the saving side's configuration exactly, or a "
                      "loss difference would be a configuration difference "
                      "rather than a re-sharding result.")
                return 1
        if hand.get("world_size") == world:
            print(f"REFUSING: the handoff was written at world size "
                  f"{hand.get('world_size')} and this process is also at world "
                  f"size {world}. Equal world sizes are the degenerate case "
                  "this phase split exists to escape, because DCP then has "
                  "nothing to re-shard; launch phase load with a different "
                  "world size.")
            return 1

    post_seed = DATA_SEED + args.pre_steps
    pre_losses, live_losses, live_ms = [], [], []
    commit_s = recover_s = None
    res = recovered = None

    if args.phase in ("both", "save"):
        # ---- live: train, commit, keep going -------------------------------
        model, opt = _fresh(hidden, layers, heads, vocab, args.seq, args.device,
                            args.sharding, rank, INIT_SEED)
        for _ in range(args.warmup):
            _step(model, opt, _seeded_batch(args.batch, args.seq, vocab,
                                            args.device, 1), mask, args.device)

        pre_losses, _ = _train_steps(model, opt, mask, args.device, args.seq,
                                     args.batch, vocab, DATA_SEED,
                                     args.pre_steps)

        t0 = time.perf_counter()
        res = save_sealed(_state_dict(model, opt), sealer, store, anchor,
                          step=args.pre_steps, staging_root=args.staging_root,
                          chunk_bytes=chunk_bytes)
        commit_s = time.perf_counter() - t0

        live_losses, live_ms = _train_steps(model, opt, mask, args.device,
                                            args.seq, args.batch, vocab,
                                            post_seed, args.post_steps)
        del model, opt
        if args.device == "cuda":
            torch.cuda.empty_cache()

    if args.phase == "save":
        # The fresh control runs on THIS side too, at the saving world size, so
        # that phase load can compare its own fresh control against this one.
        # That pair is the world-size control: if a fresh model trains the same
        # batches to the same losses at both world sizes, then any recovered
        # versus live difference is about re-sharding and not about the world
        # size having changed underneath the comparison.
        s_model, s_opt = _fresh(hidden, layers, heads, vocab, args.seq,
                                args.device, args.sharding, rank,
                                INIT_SEED + 999)
        s_fresh, _ = _train_steps(s_model, s_opt, mask, args.device, args.seq,
                                  args.batch, vocab, post_seed, args.post_steps)
        del s_model, s_opt
        if rank == 0:
            payload = {
                "_what": ("Phase save handoff for the re-sharding drill. "
                          "Carries NO key material: the job key is derived "
                          "from the job id, so only the id travels."),
                "job_id": args.job_id, "preset": args.preset, "seq": args.seq,
                "batch": args.batch, "pre_steps": args.pre_steps,
                "post_steps": args.post_steps, "sharding": args.sharding,
                "world_size": world, "commit_epoch": commit_epoch,
                "incarnation": args.incarnation, "post_seed": post_seed,
                "step": args.pre_steps,
                "commit_seconds": commit_s,
                "commit_shards": res.shard_count,
                "commit_plaintext_bytes": res.plaintext_bytes,
                "loss_at_commit": pre_losses[-1] if pre_losses else None,
                "live_losses": live_losses,
                "fresh_control_losses": s_fresh,
                "hostname": os.uname().nodename,
                "measured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            }
            with open(args.handoff, "w") as fh:
                json.dump(payload, fh, indent=1)
            print(f"commit {commit_s:.2f} s, {res.shard_count} shards, "
                  f"world size {world}")
            print(f"wrote handoff {args.handoff}")
        dist.barrier()
        return 0

    if args.phase == "load":
        # Everything the live arm produced comes from the saving side.
        live_losses = hand["live_losses"]
        commit_s = hand.get("commit_seconds")

    # ---- recovered: new process state, recover, then the same batches ---
    rec_model, rec_opt = _fresh(hidden, layers, heads, vocab, args.seq,
                                args.device, args.sharding, rank,
                                INIT_SEED + 777)
    sd = _state_dict(rec_model, rec_opt)
    t0 = time.perf_counter()
    if world > 1:
        membership = tuple(f"rank{r}" for r in range(world))
        # The drill does not claim attestation.  These stable placeholders are
        # proposal inputs only; the paper already scopes this path accordingly.
        evidence = tuple("unattested" for _ in range(world))
        recovered = load_sealed_group(
            sd, job_key, args.job_id, membership=membership,
            attestation_digests=evidence, anchor=anchor, store=store,
            staging_root=args.staging_root)
    else:
        recovered = load_sealed(
            sd, job_key, args.job_id, membership=(),
            attestation_digests=(), anchor=anchor, store=store,
            staging_root=args.staging_root)
    recover_s = time.perf_counter() - t0
    from torch.distributed.checkpoint.state_dict import set_state_dict
    set_state_dict(rec_model, rec_opt, model_state_dict=sd["model"],
                   optim_state_dict=sd["optim"])

    rec_losses, rec_ms = _train_steps(rec_model, rec_opt, mask, args.device,
                                      args.seq, args.batch, vocab, post_seed,
                                      args.post_steps)
    del rec_model, rec_opt
    if args.device == "cuda":
        torch.cuda.empty_cache()

    # ---- fresh control: the comparison is meaningless without it --------
    f_model, f_opt = _fresh(hidden, layers, heads, vocab, args.seq, args.device,
                            args.sharding, rank, INIT_SEED + 999)
    fresh_losses, _ = _train_steps(f_model, f_opt, mask, args.device, args.seq,
                                   args.batch, vocab, post_seed,
                                   args.post_steps)

    d_rec = [abs(a - b) for a, b in zip(live_losses, rec_losses)]
    d_fresh = [abs(a - b) for a, b in zip(live_losses, fresh_losses)]
    # The world-size control, present only when the phases ran at different
    # world sizes: the same fresh model, same seed, same batches, trained on
    # each side. If these agree, a recovered-versus-live difference cannot be
    # blamed on the world size having changed, which is the one confound this
    # experiment introduces by construction.
    ws_ctrl = None
    if hand and hand.get("fresh_control_losses"):
        d_ws = [abs(a - b) for a, b in
                zip(hand["fresh_control_losses"], fresh_losses)]
        ws_ctrl = {
            "_what": ("the same fresh, never-recovered model trained on the "
                      "same batches at the saving and the loading world size"),
            "world_size_save": hand.get("world_size"),
            "world_size_load": world,
            "max_abs_diff": max(d_ws) if d_ws else None,
            "mean_abs_diff": statistics.fmean(d_ws) if d_ws else None,
            "why_it_matters": ("a nonzero value here is world size, not "
                              "re-sharding, and would bound what the recovered "
                              "versus live agreement can be attributed to"),
        }
    doc = {
        "_what": ("Recover a sealed, anchored commit into a fresh model and "
                  "optimizer and continue training, against two controls: the "
                  "model that never stopped, and a model that never recovered."),
        "config": {k: v for k, v in vars(args).items()},
        "store": store_repr, "anchor": type(anchor).__name__,
        "commit_epoch": commit_epoch,
        "commit_seconds": commit_s,
        "commit_shards": (res.shard_count if res
                          else (hand.get("commit_shards") if hand else None)),
        "commit_plaintext_bytes": (res.plaintext_bytes if res
                                   else (hand.get("commit_plaintext_bytes")
                                         if hand else None)),
        "recover_seconds": recover_s,
        "recovered_incarnation": getattr(recovered, "incarnation", None),
        "recovered_step": getattr(recovered, "step", None),
        "loss_at_commit": (pre_losses[-1] if pre_losses
                           else (hand.get("loss_at_commit") if hand else None)),
        "resharding": {
            "phase": args.phase,
            "world_size_at_save": (hand.get("world_size") if hand else world),
            "world_size_at_load": world,
            "world_size_changed": bool(hand) and hand.get("world_size") != world,
            "sharding_strategy": args.sharding,
            "handoff": args.handoff,
            "world_size_control": ws_ctrl,
            "_what_is_and_is_not_shown": (
                "A checkpoint written at one world size loading at another, "
                "with the loss controls showing that the recovered state is the "
                "committed state. The DURATION IS NOT A RE-SHARDING COST on "
                "this platform: confidential-mode collectives are two to three "
                "orders of magnitude slower here, so any multi-rank timing is "
                "dominated by the interconnect rather than by the re-shard. "
                "The eviction direction, a larger world size down to a smaller "
                "one, is NOT exercised."),
        },
        "post_losses": {"live": live_losses, "recovered": rec_losses,
                        "fresh_control": fresh_losses},
        "agreement": {
            "first_step_live": live_losses[0] if live_losses else None,
            "first_step_recovered": rec_losses[0] if rec_losses else None,
            "first_step_fresh_control": fresh_losses[0] if fresh_losses else None,
            "max_abs_diff_recovered_vs_live": max(d_rec) if d_rec else None,
            "mean_abs_diff_recovered_vs_live":
                statistics.fmean(d_rec) if d_rec else None,
            "max_abs_diff_fresh_vs_live": max(d_fresh) if d_fresh else None,
            "separation_ratio": ((statistics.fmean(d_fresh)
                                  / statistics.fmean(d_rec))
                                 if d_rec and statistics.fmean(d_rec) > 0
                                 else None),
        },
        "step_ms": {"live_mean": statistics.fmean(live_ms) if live_ms else None,
                    "recovered_mean": (statistics.fmean(rec_ms)
                                       if rec_ms else None)},
        "caveats": caveats + [
            ("Written at world size {} and read at {}, so DCP performed "
             "load-time re-sharding onto a CHANGED world size. The duration is "
             "not reportable as a re-sharding cost: see resharding."
             "_what_is_and_is_not_shown.").format(hand.get("world_size"), world)
            if (hand and hand.get("world_size") != world) else
            "World size 1, so DCP load-time re-sharding is exercised only in "
            "the degenerate case where the reading world size equals the "
            "writing one. Re-sharding across a membership change is not "
            "measured here.",
            "Losses are computed by a separate forward pass before each step, "
            "so they are the loss of the model ENTERING that step and do not "
            "themselves perturb training.",
        ],
        "provenance": {
            "hostname": os.uname().nodename,
            "measured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "torch": torch.__version__,
        },
    }
    with open(args.out, "w") as fh:
        json.dump(doc, fh, indent=1)

    a = doc["agreement"]
    print(f"\ncommit {commit_s:.2f} s, recover {recover_s:.2f} s")
    print(f"loss at commit step        {doc['loss_at_commit']:.6f}")
    print(f"first post-step, live      {a['first_step_live']:.6f}")
    print(f"first post-step, recovered {a['first_step_recovered']:.6f}")
    print(f"first post-step, fresh     {a['first_step_fresh_control']:.6f}"
          "   <- control")
    print(f"mean |recovered - live|    {a['mean_abs_diff_recovered_vs_live']:.6e}")
    print(f"mean |fresh - live|        "
          f"{statistics.fmean(d_fresh):.6e}   <- control")
    if a["separation_ratio"]:
        print(f"separation ratio           {a['separation_ratio']:.1f}x")
    r = doc["resharding"]
    if r["world_size_changed"]:
        print(f"re-shard                   world size "
              f"{r['world_size_at_save']} -> {r['world_size_at_load']}")
        w = r["world_size_control"]
        if w:
            print(f"world-size control         "
                  f"mean {w['mean_abs_diff']:.6e}, max {w['max_abs_diff']:.6e}"
                  "   <- must be ~0")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
