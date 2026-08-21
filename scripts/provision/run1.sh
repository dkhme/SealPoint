#!/usr/bin/env bash
# Single-node launcher for bench/fsdp_overhead. Run ON the instance.
#
#     ./run1.sh <preset> <steps> <commit-every> <tag> <arms>
#
# WHY THIS FILE EXISTS NOW AND DID NOT BEFORE. The 2026-07-31 campaign created
# an equivalent launcher directly on the instance and never committed it, so the
# five existing 1.82 GiB replicates (rq1w, rq1x, rq1y, rq1aa, rq1ab) cannot be
# reproduced from the repository alone. Every constant below is read back OUT of
# results_raw/fsdp_overhead_124m_5k_rep1_gcp.json's own config block rather than
# chosen here, because plan item S3 adds replicates to that set and a replicate
# taken under a different batch size or warmup count is a different experiment
# wearing the same name.
#
# The recovered configuration, and where each value comes from:
#     --seq 512 --batch 4          config.seq, config.batch
#     --warmup 20                  config.warmup
#     --nccl-timeout-s 600         config.nccl_timeout_s
#     --seal-workers 24            config.seal_workers
#     --sharding shard_grad_op     config.sharding_strategy
#     --staging-root /dev/shm/...  config.store/staging evidence in the run log
#     bucket, project, prefix      config.store_repr
#     --derive-intervals 60,...    analysis.derived_interval_curve.rows
#
# Note --batch 4, NOT the --batch 1 of 62_run_fsdp_overhead.sh. That script is
# the two-node launcher and its batch size differs; using it for a single-node
# replicate would silently change the step time the whole crossover rests on.
set -uo pipefail
PRESET="$1"; STEPS="$2"; EVERY="$3"; TAG="$4"; ARMS="${5:-train_only,dcp_plain_async,sealpoint_async}"

cd "$HOME"
source "$HOME/venv/bin/activate"

# Sharding at world size 1 degrades to NO_SHARD whatever is requested; the flag
# is passed for provenance parity with the existing replicates, not for effect.
export PYTORCH_CUDA_ALLOC_CONF=${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}

set -x
torchrun --nnodes=1 --node_rank=0 --nproc_per_node=1 \
  --master_addr=127.0.0.1 --master_port=29500 \
  -m sealpoint.bench.fsdp_overhead \
  --preset "$PRESET" --seq 512 --batch 4 \
  --steps "$STEPS" --commit-every "$EVERY" --warmup 20 \
  --device cuda --backend nccl --sharding shard_grad_op \
  --seal-workers 24 --nccl-timeout-s 600 \
  --derive-intervals 60,300,900,3000 \
  --gcs-bucket sealpoint-rq1-PROJECT_ID-uc1 \
  --gcs-project PROJECT_ID --gcs-prefix "fsdp-$TAG/" \
  --anchor "$HOME/anchor.json" \
  --job-id "sealpoint-fsdp-$TAG" \
  --staging-root /dev/shm/sealpoint-staging \
  --arms "$ARMS" \
  --out "$HOME/fsdp_${TAG}.json"
RC=$?
set +x
if [ "$RC" -eq 0 ]; then echo "FSDP_OK_$TAG"; else echo "FSDP_FAIL_$TAG rc=$RC"; fi
echo "FSDP_EXIT_$TAG"
