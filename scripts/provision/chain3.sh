#!/usr/bin/env bash
# Reordered queue, 2026-07-31 ~10:50 UTC. Replaces chain.sh, which was ordered
# shortest-first for Spot safety before two defects were known. Now ordered by
# what a preemption would cost the paper.
#
# 1. rq1w/x/y, 124m at 5000 steps. MANDATORY, not a replicate. Every 124m run so
#    far used 2200 steps at every 1000, and the sealed arm's phase two is timed
#    by one drain() AFTER the step loop, so with 200 steps of loop left the drain
#    caught only the tail: 12.04 s recorded against a 17.67 s upload span, which
#    is impossible. 5000 is an exact multiple, so the last commit starts at the
#    loop end and the drain measures the whole phase two; it also gives five
#    commits, matching 608m and 1.5b. Fixes a published number that currently
#    understates overhead at 1.82 GiB and flips an RQ1 claim.
#
# 2. rq1v, the 300 s model-validation run. The paper's headline overheads and
#    both crossover intervals come from overhead(I) = (stall + ph2*(f-1))/I
#    evaluated at I = 300 s, and no run has ever used a 300 s interval: the real
#    ones were 53 s, 110 s, and 187 s. The algebra is sound; the untested part is
#    its assumption that stall, phase two, and f do not themselves depend on the
#    interval. 644 steps is one 300 s interval at the measured 466 ms baseline.
#    Two arms only: train_only gives the baseline the model divides by,
#    sealpoint_async gives the three inputs. Also better behaved than the
#    original 1.5b run, whose phase two (213 s) exceeded its own interval.
#
# 3. rq1r, the third 608m point. Confirmation rather than discovery, since the
#    124m replicates already showed reproducibility is tight where it is
#    mechanical (0.7 per cent on stall, 1.8 on f) and loose only on phase two.
#
# Deliberately NOT here, to be fired by hand afterwards so the order can still
# change: the two-node probe (needs w1 booted, and needs w0 idle), the two 1.5b
# replicates at 60 min each, and the 3b retry. The 3b configuration in the old
# plan was wrong for the same drain reason and is corrected in the run log.
set -uo pipefail
cd "$HOME"

runq() {
  local preset="$1" steps="$2" every="$3" tag="$4" arms="$5"
  if [ -f "$HOME/fsdp_${tag}_rank0.json" ]; then
    echo "=== $(date -u +%H:%M:%S) SKIP $tag, result already present"
    return 0
  fi
  echo "=== $(date -u +%H:%M:%S) START $tag: $preset $steps steps every $every [$arms]"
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
echo "=== CHAIN3 START $(date -u)"
runq 124m 5000 1000 rq1w "$A3"
runq 124m 5000 1000 rq1x "$A3"
runq 124m 5000 1000 rq1y "$A3"
runq 1.5b 3300  644 rq1v train_only,sealpoint_async
runq 608m 3000  600 rq1r "$A3"
echo "=== CHAIN3 DONE $(date -u)"
