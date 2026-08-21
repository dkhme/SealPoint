#!/usr/bin/env bash
# S6: write a commit at one world size and load it at another, so DCP performs
# load-time re-sharding for real. Used 2026-08-08; reported at sec:eval-reshard.
#
#   72_reshard_two_phase.sh <tag> [preset] [seq] [batch] [pre] [post]
#
# WHY CPU COLLECTIVES. NCCL refuses two ranks of one communicator on a single GPU
# ("invalid usage", and it is not a configuration error), and a confidential A3
# carries exactly one GPU. A two-rank GPU run therefore needs a second
# confidential instance, and every FSDP all-gather then crosses the interconnect
# this paper measures at 597x slower for large messages, which is the same reason
# the COST half of re-sharding is unobtainable on this shape. Re-sharding is a
# function of world size and state-dict layout rather than of device, so CPU
# collectives establish the correctness claim without importing that confound.
#
# WHY THE ANCHOR IS THE TEST DOUBLE HERE. Against the deployed service this
# cannot complete: load_sealed calls recover() on EVERY rank and recover()
# appends an AdmissionRecord, so world size two submits two admissions for one
# membership change and the service refuses the second as a non-successor epoch.
# The refusal is correct. The gap is that the recovery entry point is not
# rank-aware while 05_design_recovery specifies one admission per recovering
# group, and it is invisible at world size 1 where one caller and one group are
# the same thing. See claim_evidence.md row D10-gap. The STORE is real.
#
# WHAT THE OUTPUT IS FOR. The load-phase report carries a three-way comparison:
# recovered vs live (the fidelity claim), a fresh never-recovered control (which
# shows the agreement is not trivially satisfied), and a WORLD-SIZE control, the
# same fresh model trained on both sides. The third is not optional: this
# experiment changes the world size, so without it a recovered-vs-live difference
# could be the world size rather than the re-shard.
set -uo pipefail
TAG="${1:?tag}"
PRESET="${2:-89m}"; SEQ="${3:-512}"; BATCH="${4:-1}"
PRE="${5:-5}"; POST="${6:-20}"
H="$HOME"
cd "$H/SealPoint"
. "$H/venv/bin/activate"
export PYTHONUNBUFFERED=1

D="$H/s6_$TAG"
if [ -e "$D" ]; then echo "REFUSING: $D exists; pick a new tag"; exit 1; fi
mkdir -p "$D"

COMMON=(--preset "$PRESET" --seq "$SEQ" --batch "$BATCH"
        --pre-steps "$PRE" --post-steps "$POST" --warmup 1
        --device cpu --backend gloo --sharding shard_grad_op
        --store gcs --gcs-bucket sealpoint-rq1-PROJECT_ID-uc1
        --gcs-project PROJECT_ID --gcs-prefix "s6-$TAG/"
        --anchor local --anchor-path "$D/ledger"
        --job-id "sealpoint-s6-$TAG"
        --staging-root /dev/shm/sealpoint-staging)

echo "=== $(date -u +%H:%M:%S) SAVE at world size 1"
torchrun --nnodes=1 --nproc_per_node=1 --master_port=29561 \
  -m sealpoint.bench.resume_train "${COMMON[@]}" \
  --phase save --handoff "$D/handoff.json" --out "$D/s6_save.json" 2>&1 \
  | grep -viE "UserWarning|warnings.warn|return func|_init_core_state" | tail -6
if [ ! -f "$D/handoff.json" ]; then
  echo "=== SAVE FAILED, no handoff written. Not attempting the load."; exit 1
fi

echo "=== $(date -u +%H:%M:%S) LOAD at world size 2"
torchrun --nnodes=1 --nproc_per_node=2 --master_port=29562 \
  -m sealpoint.bench.resume_train "${COMMON[@]}" \
  --phase load --handoff "$D/handoff.json" --out "$D/s6_load.json" 2>&1 \
  | grep -viE "UserWarning|warnings.warn|return func|_init_core_state" | tail -14
echo "=== S6_DONE $(date -u +%H:%M:%S) ==="
