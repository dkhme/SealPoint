#!/usr/bin/env bash
# Retire chain3 once its three 124m re-runs have landed, and hand over to
# chain4, whose rq1v step count is corrected from 3300 to 3220.
#
# chain3 is not edited in place. A running bash script is read incrementally,
# so editing one under itself can change what the interpreter executes next.
# Killing it at a known-safe point and starting a corrected script is the only
# clean handover.
#
# Kill pattern `chain[3].sh` matches chain3.sh and cannot match this script or
# chain4.sh. Also reap any rq1v that chain3 managed to start with the wrong step
# count, so a partial-phase-two result cannot be left on disk to be collected by
# mistake, and delete its result file if one appeared.
set -uo pipefail
cd "$HOME"

echo "swap2: waiting for the third 124m re-run, rq1y $(date -u)"
until [ -f "$HOME/fsdp_rq1y_rank0.json" ]; do sleep 30; done
echo "swap2: rq1y present $(date -u)"
sleep 20

pkill -f "chain[3].sh"   > /dev/null 2>&1
pkill -f "fsdp-rq1[v]"   > /dev/null 2>&1
sleep 10
if [ -f "$HOME/fsdp_rq1v_rank0.json" ]; then
  mv "$HOME/fsdp_rq1v_rank0.json" "$HOME/DISCARD_rq1v_3300steps_partial_phase_two.json"
  echo "swap2: moved aside an rq1v result taken at the wrong step count"
fi
rm -rf /dev/shm/sealpoint-staging/* > /dev/null 2>&1
rm -f  /dev/shm/psm_*               > /dev/null 2>&1
df -h /dev/shm | tail -1

echo "swap2: starting chain4 $(date -u)"
exec ./chain4.sh > chain4.log 2>&1
