#!/usr/bin/env bash
# S4: PyTorch's own dcp.async_save as ladder rung 5, at 124m (1.82 GiB), N=3.
#
# WHY FOUR ARMS IN ONE RUN, AND NOT A SEPARATE RUN PER ARM.
# The quantity under test is a DIFFERENCE: the stall dcp.async_save imposes
# against the stall our own thread-wrapped dcp.save imposes, and against the
# sealed arm. Measuring the arms in separate runs would put session variance
# inside the difference. All four run back to back on one model instance, which
# is how the existing ladder was measured.
#
# WHY N=3 AND NOT ONE RUN.
# The comparator is not a point. dcp_plain_async's own stall across the five
# existing 124m replicates spans 2545.9 to 2705.4 ms, about 6 percent, and
# across the three 1.5b replicates 23463.6 to 24577.1 ms. Any difference this
# experiment could find is the same order as that spread, so a single run could
# not tell a real effect from run-to-run noise. The paper reports means with
# observed ranges at these sample counts and declines confidence intervals;
# three replicates is what that discipline needs.
#
# Configuration is rq1w's, so the new rung sits on the same curve as the arms it
# is compared against: 5000 steps at --commit-every 1000, five commits, so the
# drain after the loop measures a whole phase two.
#
# THE RISK, ACCEPTED BY HUNG IN ADVANCE. If async_save imposes a SMALLER stall
# than our hand-rolled arm, the price-of-confidentiality subtraction gets larger
# and the headline gets worse. Report it either way. Do not keep the hand-rolled
# arm as the comparator because it flatters the result.
set -uo pipefail
cd "$HOME"

runq() {
  local preset="$1" steps="$2" every="$3" tag="$4" arms="$5"
  if [ $(( steps % every )) -ne 0 ]; then
    echo "=== REFUSING $tag: $steps is not a multiple of $every"; return 1
  fi
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) SKIP $tag, result already present"; return 0
  fi
  echo "=== $(date -u +%H:%M:%S) START $tag: $preset $steps steps every $every"
  ./run1b.sh "$preset" "$steps" "$every" "$tag" "$arms" > "${tag}.launch" 2>&1
  local rc=$?
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) OK $tag rc=$rc"
  else
    echo "=== $(date -u +%H:%M:%S) FAILED $tag rc=$rc, NO RESULT FILE"
    tail -30 "${tag}.launch"
  fi
  pkill -f "fsdp-${tag}" > /dev/null 2>&1
  sleep 5
  rm -rf /dev/shm/sealpoint-staging/* > /dev/null 2>&1
  rm -f /dev/shm/psm_* > /dev/null 2>&1
  df -h /dev/shm | tail -1
}

A4=train_only,dcp_plain_async,dcp_asyncsave,sealpoint_async
echo "=== S4 124m CHAIN START $(date -u) ==="
runq 124m 5000 1000 s4a124 "$A4"
runq 124m 5000 1000 s4b124 "$A4"
runq 124m 5000 1000 s4c124 "$A4"
echo "=== S4 124m CHAIN DONE $(date -u) ==="

echo "=== drain integrity gate ==="
. ~/venv/bin/activate
python ~/SealPoint/scripts/drain_integrity.py \
    "$HOME"/fsdp_s4a124_rank0.json "$HOME"/fsdp_s4b124_rank0.json \
    "$HOME"/fsdp_s4c124_rank0.json 2>&1 | tail -30

echo "=== stall comparison, the quantity under test ==="
python - <<'PY'
import glob, json, statistics
rows = {}
for f in sorted(glob.glob("/home/hungdang/fsdp_s4?124_rank0.json")):
    a = json.load(open(f))["analysis"]["arms"]
    for arm, v in a.items():
        if v.get("stall_ms_mean") is not None:
            rows.setdefault(arm, []).append(v["stall_ms_mean"])
for arm, xs in rows.items():
    print(f"{arm:20s} n={len(xs)} mean={statistics.fmean(xs):9.1f} ms  "
          f"range {min(xs):9.1f} to {max(xs):9.1f}")
if "dcp_asyncsave" in rows and "dcp_plain_async" in rows:
    a = statistics.fmean(rows["dcp_asyncsave"])
    b = statistics.fmean(rows["dcp_plain_async"])
    print(f"\nasync_save is {a - b:+.1f} ms against our own async arm "
          f"({100 * (a - b) / b:+.1f} percent)")
    print("A NEGATIVE number means the named artifact stalls LESS than our "
          "reimplementation, which makes the confidentiality subtraction worse. "
          "Report it either way.")
PY
echo "=== S4_124M_DONE ==="
