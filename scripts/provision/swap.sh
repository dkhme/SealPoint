#!/usr/bin/env bash
# Wait for the in-flight 608m run to finish, then retire chain.sh and start
# chain3.sh in its place. Runs detached on the box so a dropped ssh session
# cannot orphan the handover.
#
# chain.sh was ordered shortest-first, which was right for Spot exposure and
# wrong once two defects were found. chain3.sh is ordered by what a preemption
# would cost the paper: the mandatory 124m re-run first, then the 300 s model
# validation, then the remaining confirmation replicate.
#
# The kill pattern is `chai[n].sh`, which matches chain.sh and NOT chain3.sh:
# the regex is "chain" plus any single character plus "sh", so it accepts
# "chain" "." "sh" and rejects "chain" "3" ".s". It also cannot match this
# script's own command line. That care is not academic; a bare
# `pkill -f fsdp-rq1g` earlier in this campaign matched the supervising ssh
# command and killed the shell that issued it.
set -uo pipefail
cd "$HOME"

echo "swap: waiting for rq1q to land $(date -u)"
until [ -f "$HOME/fsdp_rq1q_rank0.json" ]; do sleep 30; done
echo "swap: rq1q present $(date -u), letting chain.sh close out its bookkeeping"
sleep 20

pkill -f "chai[n].sh"          > /dev/null 2>&1
pkill -f "fsdp-rq1[r]"         > /dev/null 2>&1
sleep 10
rm -rf /dev/shm/sealpoint-staging/* > /dev/null 2>&1
rm -f  /dev/shm/psm_*               > /dev/null 2>&1
df -h /dev/shm | tail -1

echo "swap: starting chain3 $(date -u)"
exec ./chain3.sh > chain3.log 2>&1
