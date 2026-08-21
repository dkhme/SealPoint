#!/usr/bin/env bash
# Two-node SHARDED step measurement. Run on BOTH instances, w0 as node rank 0.
#
#   w0:  ./run2.sh 0 [STEPS] [WARMUP] [PRESET] [TAG]
#   w1:  ./run2.sh 1 [STEPS] [WARMUP] [PRESET] [TAG]
#
# Purpose. The evaluation's single biggest structural decision is that commit
# cost is measured at world size 1, and it rests on an INFERENCE: a cross-node
# all-reduce measures 9.08 MiB/s at 64 MiB and 6.58 at 512 MiB, therefore a
# two-node sharded step would be dominated by collective time and would report
# the interconnect rather than the checkpointing. This measures the step
# directly, so the argument rests on a measurement instead of an implication.
# It also retires the 87 s per step figure that
# results_raw/nccl_collective_rate_gcp.json marks "Unresolved. Do not cite."
#
# Sizing. At 9 MiB/s an all-reduce of the 124m model's roughly 0.65 GB of
# gradients takes on the order of 70 s, so a handful of steps is decisive and
# twenty would be wasteful. Two warmup steps plus six measured steps is about
# eleven minutes. The NCCL timeout is raised to 900 s because the earlier probe
# lost its 512 MiB measurement to its own 45 s watchdog.
#
# No store and no anchor flags. `--arms train_only` still causes main() to build
# both, but with the flags omitted they default to a local directory and a local
# file ledger, so w1 needs only a venv and the package: no bucket credentials
# and no CCF certificates. Note that cloud_commit._build_store REFUSES to fall
# back to a local directory if a bucket was requested and could not be opened,
# which is why omitting the flag entirely is the correct way to ask for local.
set -uo pipefail
NODE_RANK="${1:?node rank 0 or 1}"
STEPS="${2:-6}"
WARM="${3:-2}"
PRESET="${4:-124m}"
TAG="${5:-nn2}"
MASTER=10.128.0.13          # sealpoint-w0 internal IP

cd "$HOME"; source "$HOME/venv/bin/activate"
export PYTORCH_CUDA_ALLOC_CONF=${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}
# Surface what NCCL chose, so a slow result can be attributed rather than guessed
# at. This is diagnosis, not tuning: nothing here changes the transport.
export NCCL_DEBUG=${NCCL_DEBUG:-INFO}
export NCCL_DEBUG_SUBSYS=${NCCL_DEBUG_SUBSYS:-INIT,NET}

set -x
torchrun --nnodes=2 --node_rank="$NODE_RANK" --nproc_per_node=1 \
  --master_addr="$MASTER" --master_port=29500 \
  -m sealpoint.bench.fsdp_overhead \
  --preset "$PRESET" --seq 512 --batch 4 \
  --steps "$STEPS" --warmup "$WARM" --commit-every 0 \
  --device cuda --backend nccl --sharding shard_grad_op \
  --nccl-timeout-s 900 --derive-intervals 300 \
  --arms train_only --out "$HOME/fsdp_${TAG}.json"
RC=$?
set +x
echo "FSDP_RC_${TAG}=$RC"
