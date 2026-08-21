#!/usr/bin/env bash
# The two remaining 1.5b replicates, to bring 18.07 GiB to N=3 as Hung asked.
#
# Configuration copied from rq1h exactly, 2000 steps at --commit-every 400, so
# these are replicates and not new configurations. 2000 / 400 = 5 exactly, so the
# last commit starts at the loop end and the drain measures a whole phase two.
#
# Note what this cadence is and is not. At 400 steps the 1.5b pipeline is
# SATURATED, phase two about 214 s against a 186 s interval, and the run log
# records the consequence: five commits merge into one continuous contended
# window, so these runs cannot yield a contention SHAPE. That is fine and
# expected. They exist to replicate rq1h's stall, phase two, and contention
# factor, and the shape at this size is already measured by rq1v at a 300 s
# interval where the windows separate.
#
# Runs while the non-confidential control pair is provisioned and probed, since
# those are separate instances and do not contend with w0.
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
  free -g | head -2
  df -h /dev/shm | tail -1
}

A3=train_only,dcp_plain_async,sealpoint_async
echo "=== CHAIN5 START $(date -u)"
runq 1.5b 2000 400 rq1s "$A3"
runq 1.5b 2000 400 rq1t "$A3"
echo "=== CHAIN5 DONE $(date -u)"
