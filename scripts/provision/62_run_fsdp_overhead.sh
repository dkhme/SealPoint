#!/usr/bin/env bash
# RQ1 steady-state overhead on two confidential H100s.
# Reports success or failure HONESTLY: an unconditional success echo made a
# SIGABRT look like a completed run.
set -uo pipefail
RANK="$1"; PRESET="$2"; STEPS="$3"; EVERY="$4"; TAG="$5"
MASTER="${6:-10.128.0.13}"; SHARD="${7:-shard_grad_op}"; ARMS="${8:-}"
cd "$HOME"
source "$HOME/venv/bin/activate"
EXTRA=()
[ -n "$ARMS" ] && EXTRA+=(--arms "$ARMS")
set -x
torchrun --nnodes=2 --node_rank="$RANK" --nproc_per_node=1 \
  --master_addr="$MASTER" --master_port=29500 \
  -m sealpoint.bench.fsdp_overhead \
  --preset "$PRESET" --seq 512 --batch 1 \
  --steps "$STEPS" --commit-every "$EVERY" --warmup 5 \
  --device cuda --backend nccl --sharding "$SHARD" \
  --nccl-timeout-s 3600 \
  --derive-intervals 60,300,900,3000 \
  --gcs-bucket sealpoint-rq1-PROJECT_ID-uc1 \
  --gcs-project PROJECT_ID --gcs-prefix "fsdp-$TAG/" \
  --anchor "$HOME/anchor.json" \
  --job-id "sealpoint-fsdp-$TAG" \
  --staging-root /dev/shm/sealpoint-staging \
  --out "$HOME/fsdp_${TAG}.json" "${EXTRA[@]}"
RC=$?
set +x
if [ "$RC" -eq 0 ]; then echo "FSDP_OK_$TAG"; else echo "FSDP_FAIL_$TAG rc=$RC"; fi
echo "FSDP_EXIT_$TAG"
