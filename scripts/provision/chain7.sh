#!/usr/bin/env bash
# 18.07 GiB at a NON-SATURATED cadence, two replicates, to take that point to N=3.
#
# Why this configuration and not the curve's. The curve's 18.07 GiB rows use
# --commit-every 400, where an interval is 187 s of undisturbed training against
# a 222 s phase two, so the cadence is saturated: two of the three runs there
# skipped commits and the harness withheld their contention factor. rq1v already
# ran 3220 steps at --commit-every 644, which is 334 s of training per interval
# against the same 222 s commit, comfortably sustainable, and it is N=1. These
# two runs make that point N=3.
#
# What it buys the paper: the largest state gets an ACCEPTED contention factor
# from three runs instead of one, and the evaluation gains a demonstrated
# sustainable cadence where it currently only computes one from the crossover.
#
# 3220 / 644 = 5 exactly, so the drain after the loop measures a whole phase two,
# and the guard below refuses anything else. The second drain-integrity condition,
# that the final commit request is ACCEPTED and not skipped, cannot be enforced up
# front; scripts/drain_integrity.py checks it after the fact and these runs are not
# to be used unless they pass it.
set -uo pipefail
cd "$HOME"

PY=./venv/bin/torchrun
BUCKET=sealpoint-rq1-PROJECT_ID-uc1
PROJECT=PROJECT_ID

runq() {
  local preset="$1" steps="$2" every="$3" tag="$4" arms="$5"
  if [ $(( steps % every )) -ne 0 ]; then
    echo "=== REFUSING $tag: $steps is not a multiple of $every, so the drain"
    echo "=== after the loop would measure a partial phase two."
    return 1
  fi
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) SKIP $tag, result already present"
    return 0
  fi
  echo "=== $(date -u +%H:%M:%S) START $tag: $preset $steps steps every $every, $(( steps / every )) commits"
  $PY --nnodes=1 --nproc_per_node=1 --master_addr=127.0.0.1 --master_port=29500 \
      -m sealpoint.bench.fsdp_overhead \
      --preset "$preset" --seq 512 --batch 4 --steps "$steps" \
      --commit-every "$every" --warmup 20 --device cuda --backend nccl \
      --sharding shard_grad_op --nccl-timeout-s 600 \
      --derive-intervals 60,300,900,3000 \
      --gcs-bucket "$BUCKET" --gcs-project "$PROJECT" --gcs-prefix "fsdp-${tag}/" \
      --anchor "$HOME/anchor.json" --job-id "sealpoint-fsdp-${tag}" \
      --staging-root /dev/shm/sealpoint-staging \
      --arms "$arms" --out "$HOME/fsdp_${tag}.json" > "${tag}.launch" 2>&1
  local rc=$?
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) OK $tag rc=$rc"
  else
    echo "=== $(date -u +%H:%M:%S) FAILED $tag rc=$rc, NO RESULT FILE"
    tail -20 "${tag}.launch"
  fi
  pkill -f "fsdp-${tag}" > /dev/null 2>&1
  sleep 5
  rm -rf /dev/shm/sealpoint-staging/* > /dev/null 2>&1
  rm -f /dev/shm/psm_* > /dev/null 2>&1
  df -h /dev/shm | tail -1
}

A3=train_only,dcp_plain_async,sealpoint_async
echo "=== CHAIN7 START $(date -u)"
runq 1.5b 3220 644 rq1ac "$A3"
runq 1.5b 3220 644 rq1ad "$A3"
echo "=== CHAIN7 DONE $(date -u)"
