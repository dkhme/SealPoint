#!/usr/bin/env bash
# SealPoint testbed, step 10: request A3 GPU quota.
#
# *** DO THIS FIRST. IT HAS APPROVAL LATENCY. ***
#
# Quota increases are reviewed by Google, not granted on request, and the
# turnaround is days, not minutes. Everything else in this directory is
# blocked on it: 20_create_worker.sh cannot succeed without approved
# NVIDIA_H100_GPUS (or the preemptible/flex-start equivalent) in the target
# zone, and capacity -- not budget -- is the binding constraint on this
# platform (docs/notes.md; TEE_Aligned_Confidential_FSDP_wip.md).
#
# Request in ALL THREE eligible zones, not just your preferred one.
# Confidential a3-highgpu-1g exists in exactly europe-west4-c,
# us-central1-a, and us-east5-a; an approval in one zone is worth nothing
# if that zone has no capacity the week you need it.
#
# THIS SCRIPT PRINTS INSTRUCTIONS AND READ-ONLY INSPECTION COMMANDS.
# IT CREATES NOTHING AND COSTS NOTHING. Quota increase requests are
# console-driven; the manual steps are marked MANUAL below.

set -euo pipefail
source "$(dirname "$0")/00_env.sh"

sp_banner "Step 10: A3 GPU quota (READ-ONLY -- prints instructions)"

echo "About to: show your current quota, then print the console URLs and"
echo "the exact per-zone requests to file. Nothing is created or changed."
echo

# --------------------------------------------------------------------------
# Part 1 -- what you have now (automated, read-only)
# --------------------------------------------------------------------------
sp_banner "1. Current GPU quota (read-only)"

echo "+ gcloud compute regions describe <region> --project=${PROJECT}"
echo "  (the QUOTAS block lists GPU limits and current usage per region)"
echo
for z in "${SEALPOINT_ELIGIBLE_ZONES[@]}"; do
  r="${z%-*}"
  echo "--- region ${r} (for zone ${z}) ---"
  # VERIFY: the exact metric names Google reports for confidential A3.
  # As of writing the commonly seen names are NVIDIA_H100_GPUS and
  # PREEMPTIBLE_NVIDIA_H100_GPUS, but confidential and flex-start capacity
  # may be metered under different metrics. Read the FULL quota list once
  # (drop the --format filter below) before assuming these two are all
  # that matter.
  gcloud compute regions describe "${r}" \
      --project="${PROJECT}" \
      --format="value(quotas)" 2>/dev/null \
    | tr ';' '\n' | grep -i -E "h100|gpu" || echo "  (no GPU quota lines)"
  echo
done

echo "To read the complete, unfiltered quota list for one region:"
echo "    gcloud compute regions describe ${REGION} --project=${PROJECT}"
echo
echo "Newer quota surface (project-level quota info), if enabled for you:"
echo "    # VERIFY: gcloud alpha/beta quotas commands move between tracks."
echo "    #         Check 'gcloud alpha quotas --help' before relying on this."
echo "    gcloud alpha quotas info list \\"
echo "        --service=compute.googleapis.com \\"
echo "        --project=${PROJECT}"
echo

# --------------------------------------------------------------------------
# Part 2 -- filing the increase (MANUAL, console)
# --------------------------------------------------------------------------
sp_banner "2. File the increase -- MANUAL, in the console"

cat <<EOF
There is no reliable, stable gcloud command that FILES a quota increase
request; the flow is console-driven and this script deliberately does not
pretend otherwise. Open:

  Quotas page (filter by metric and location):
    https://console.cloud.google.com/iam-admin/quotas?project=${PROJECT}

  All-services quota page:
    https://console.cloud.google.com/quotas?project=${PROJECT}

MANUAL steps, per zone:
  1. Filter the quota list by Service = "Compute Engine API".
  2. Filter by the GPU metric. For confidential A3 you are looking for the
     H100 metrics -- check BOTH the on-demand and the preemptible/Spot
     variants, because confidential A3 is Spot/flex-start only and the
     Spot metric is the one that actually gates you.
     # VERIFY: which metric flex-start capacity draws against. flex-start
     #         is a distinct provisioning model from Spot (docs/notes.md);
     #         do not assume one approval covers the other. Ask in the
     #         request description if the console does not make it clear.
  3. Filter by Location and file a SEPARATE request for each of:
EOF
for z in "${SEALPOINT_ELIGIBLE_ZONES[@]}"; do
  echo "         - ${z}   (region ${z%-*})"
done
cat <<EOF
  4. Requested value: at least 2 H100 GPUs per zone. The testbed is TWO
     a3-highgpu-1g instances, because no multi-GPU confidential shape
     exists, so two ranks is the floor that exercises sharding at all.
     Ask for headroom if you intend the Tier-2 four-VM membership matrix.
  5. In the justification, say plainly: confidential computing research,
     Intel TDX + H100 CC mode, Spot and flex-start only, two-instance
     sharded testbed, academic paper artifact. Specific justifications are
     approved faster than generic ones.

Also confirm, while you are in the console, that these are enabled:
    gcloud services enable compute.googleapis.com --project=${PROJECT}
    gcloud services enable storage.googleapis.com --project=${PROJECT}
    # VERIFY: whether Confidential Space / attestation and Cloud KMS need
    #         separate API enablement for the attestation-gated key release
    #         path (confidentialcomputing.googleapis.com, cloudkms.googleapis.com).
    #         Section 7 of the paper depends on that path; it is NOT
    #         exercised by these scripts.

EOF

sp_banner "3. What to do while you wait"

cat <<EOF
Quota approval is the long pole. Everything below runs today, on any
machine, and is what stops you debugging setup on a paid H100:

    python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
    python -m sealpoint.adversarial.harness
    python -m sealpoint.bench.commit_cost --mb 64 --shards 8 --reps 5
    python -m sealpoint.bench.cloud_commit --reps 5      # local-store dry run

The last one is worth doing before the instance exists: it exercises the
exact code path the instance run will take, and its caveat list tells you
precisely which terms were skipped for want of hardware.

NOTHING IN THIS SCRIPT COSTS MONEY. Costs begin at 20_create_worker.sh.
EOF
