#!/usr/bin/env bash
# S5: the fourth curve point, preset 89m at a measured 1.0019 GiB per rank, N=3.
# Used 2026-08-08. This is the run that changed the paper's answer: at 1.00 GiB
# the 3% target at a five-minute interval is MET in three of three replicates
# (1.88%, crossover 188 s), where the paper had previously concluded it was met at
# no size measured.
#
# Uses run1.sh and NOT run1b.sh, deliberately, so these runs join the size curve
# on exactly the terms the eight 1.82 GiB replicates used: nccl backend, batch 4,
# arms train_only,dcp_plain_async,sealpoint_async. run1b.sh exists only for the
# dcp_asyncsave rung, which forces a CPU-inclusive process group.
#
# NOTE ON EPOCH. fsdp_overhead takes the commit epoch from the ledger when
# --epoch is 0. S1a's re-admission episodes advance the ledger, so these runs
# committed at epoch 6 rather than the 0 the earlier replicates used. That does
# not change the work: the epoch is a fixed-size field in the commit record and
# the manifest, and the per-incarnation HKDF derivation runs once per job rather
# than per shard. Each result records commit_epoch alongside
# commit_epoch_requested, so the artifact says which it used.
#
# THE SMOKE GATE IS NOT OPTIONAL. A new preset can fail to build for reasons a
# 40-step run finds in a minute (89m uses 8 heads because 12 does not divide 512),
# and three full runs cost about 35 minutes of instance time. S4 taught this the
# expensive way by dying on an assertion after the chain had started.
set -uo pipefail
cd "$HOME"
ARMS=train_only,dcp_plain_async,sealpoint_async
PRESET="${1:-89m}"

echo "=== SMOKE 40 steps before paying for three runs $(date -u) ==="
./run1.sh "$PRESET" 40 10 s5smoke "$ARMS" > s5smoke.launch 2>&1
if [ ! -f "$HOME/fsdp_s5smoke_rank0.json" ]; then
  echo "=== SMOKE FAILED, ABORTING THE CHAIN. tail:"; tail -30 s5smoke.launch
  echo "=== S5_ABORTED ==="; exit 1
fi
~/venv/bin/python - <<'PY'
import json
d = json.load(open("/home/hungdang/fsdp_s5smoke_rank0.json"))
c = d["config"]; a = d["analysis"]["arms"]["sealpoint_async"]
print(f"SMOKE OK: preset={c['preset']} params={c['parameters_total']:,} "
      f"expected_gib={c.get('per_rank_state_gib_expected')} "
      f"measured_gib={a.get('snapshot_gib_measured'):.4f} "
      f"shards={a.get('snapshot_shards')} epoch={c.get('commit_epoch')}")
PY
pkill -f "fsdp-s5smoke" > /dev/null 2>&1; sleep 5
rm -rf /dev/shm/sealpoint-staging/* /dev/shm/psm_* > /dev/null 2>&1

runq() {
  local tag="$1"
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then echo "=== SKIP $tag"; return 0; fi
  echo "=== $(date -u +%H:%M:%S) START $tag"
  ./run1.sh "$PRESET" 5000 1000 "$tag" "$ARMS" > "${tag}.launch" 2>&1
  local rc=$?
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) OK $tag rc=$rc"
  else
    echo "=== $(date -u +%H:%M:%S) FAILED $tag rc=$rc"; tail -30 "${tag}.launch"
  fi
  pkill -f "fsdp-${tag}" > /dev/null 2>&1; sleep 5
  rm -rf /dev/shm/sealpoint-staging/* /dev/shm/psm_* > /dev/null 2>&1
}
for t in s5a s5b s5c; do runq "$t"; done

echo "=== drain integrity gate ==="
~/venv/bin/python ~/SealPoint/scripts/drain_integrity.py \
  "$HOME"/fsdp_s5a_rank0.json "$HOME"/fsdp_s5b_rank0.json \
  "$HOME"/fsdp_s5c_rank0.json 2>&1 | tail -12
echo "=== S5_DONE ==="
