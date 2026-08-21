#!/usr/bin/env bash
# Two more replicates at the smallest state, taking 1.82 GiB to N=5.
#
# Why this size and not the others. The paper's primary size-independent number
# is the interval at which overhead falls below 3 percent, and that crossover is
# DECIDED at 1.82 GiB: the three runs already in hand give 287, 318, and 283 s,
# so two of three clear a five-minute budget and one does not. The spread comes
# almost entirely from one run's contention factor (1.274 against 1.248 and
# 1.249). Two more samples say whether that run is an outlier or whether the
# distribution genuinely straddles the target, and at this size a run is about
# 18 minutes and a few dollars. The larger sizes stay at N=3, where the ranges
# are already tight and a replicate costs an hour.
#
# Configuration copied from rq1w/rq1x/rq1y exactly: 5000 steps at
# --commit-every 1000, default 1 GiB chunking. 5000 / 1000 = 5, so the drain
# after the loop measures a whole phase two.
#
# Whatever these two produce is what gets reported, including the case where the
# mean crosses back above 3 percent. Replicating where the estimate matters is
# legitimate; choosing which replicates to keep is not.
set -uo pipefail
cd "$HOME"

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
  ./run1.sh "$preset" "$steps" "$every" "$tag" "$arms" > "${tag}.launch" 2>&1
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
echo "=== CHAIN6 START $(date -u)"
runq 124m 5000 1000 rq1aa "$A3"
runq 124m 5000 1000 rq1ab "$A3"
echo "=== CHAIN6 DONE $(date -u)"
