#!/usr/bin/env bash
# Corrects chain3's last two entries. chain3 is left to finish the three 124m
# re-runs, which are configured correctly, and is then retired by swap2.sh.
#
# THE FIX: chain3 asked for rq1v at 3300 steps with --commit-every 644. That
# leaves the last commit starting at step 3220 with 80 steps, about 38 s, of loop
# still to run, so sched.drain() would have caught a PARTIAL phase two, roughly
# 175 s of a 213 s phase. That is precisely the defect this run exists to work
# around at 124m, reintroduced into the run meant to validate the model. Five
# intervals is 5 x 644 = 3220 steps exactly, so 3220 is the only correct step
# count here and the last commit starts at the loop end.
#
# The rule, worth stating once: for the sealed arm, steps MUST be an exact
# multiple of --commit-every, or phase two is measured short by the duration of
# whatever loop remains. Checked for every entry below and for the three 124m
# re-runs in chain3 (5000 / 1000 = 5 exactly) and for rq1r (3000 / 600 = 5).
set -uo pipefail
cd "$HOME"

runq() {
  local preset="$1" steps="$2" every="$3" tag="$4" arms="$5"
  if [ $(( steps % every )) -ne 0 ]; then
    echo "=== REFUSING $tag: $steps steps is not a multiple of $every, so the"
    echo "=== drain after the loop would measure a partial phase two."
    return 1
  fi
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) SKIP $tag, result already present"
    return 0
  fi
  echo "=== $(date -u +%H:%M:%S) START $tag: $preset $steps steps every $every, $(( steps / every )) commits [$arms]"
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

echo "=== CHAIN4 START $(date -u)"
runq 1.5b 3220  644 rq1v train_only,sealpoint_async
runq 608m 3000  600 rq1r train_only,dcp_plain_async,sealpoint_async
echo "=== CHAIN4 DONE $(date -u)"
