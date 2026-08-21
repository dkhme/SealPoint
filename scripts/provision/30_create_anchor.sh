#!/usr/bin/env bash
# SealPoint testbed, step 30: create the three-node freshness anchor.
#
# Three small n2d AMD SEV-SNP confidential VMs, one per zone.
#
# WHY THREE, AND WHY SPREAD ACROSS ZONES
# --------------------------------------
# The anchor is self-hosted because it has to be: Google Cloud publishes no
# managed confidential-ledger service, so the Azure escape hatch of
# delegating to a managed CCF instance does not exist here (docs/notes.md).
# That means the job owner operates the freshness root -- which the threat
# model wanted anyway, since a freshness root operated by the adversary of
# Section 3 would make the guarantee circular.
#
# It also means the anchor inherits a residual the design cannot erase: the
# anchor's own state continuity RECURSES. An operator who consistently rolls
# back the persistent state of ALL THREE anchor nodes forks history one
# level down. Cross-zone placement is the mitigation -- it raises the cost
# of a coordinated rollback of every node from "one host" to "three
# independent failure domains" -- and the paper's Discussion names the
# recursion plainly rather than claiming it is closed. (The only
# construction that fully escapes it is placing a node off-provider; that is
# named as future work, not done here.)
#
# So: three nodes, three zones, and do not "simplify" this to one node.
#
# COST: three n2d CVMs, on the order of USD 0.5/hour combined
# (TEE_Aligned_Confidential_FSDP_wip.md -- an estimate, re-check billing).
# Small beside the H100s, but not free, and easy to forget. 90_teardown.sh.
#
# Set SEALPOINT_DRY_RUN=1 to print the commands without creating anything.

set -euo pipefail
source "$(dirname "$0")/00_env.sh"

sp_banner "Step 30: create the ${ANCHOR_NODE_COUNT}-node SEV-SNP anchor"
echo "About to create ${ANCHOR_NODE_COUNT} ${ANCHOR_MACHINE_TYPE} confidential VMs,"
echo "one in each of: ${ANCHOR_ZONES[*]}"
echo "project ${PROJECT}. THIS COSTS MONEY."
echo

for i in $(seq 0 $((ANCHOR_NODE_COUNT - 1))); do
  name="${ANCHOR_NAMES[$i]}"
  zone="${ANCHOR_ZONES[$i]}"

  # Idempotent: skip anything that already exists.
  if gcloud compute instances describe "${name}" \
        --project="${PROJECT}" --zone="${zone}" >/dev/null 2>&1; then
    echo "  [skip] ${name} already exists in ${zone}."
    continue
  fi

  ARGS=(
    compute instances create "${name}"
    --project="${PROJECT}"
    --zone="${zone}"
    --machine-type="${ANCHOR_MACHINE_TYPE}"

    # AMD SEV-SNP. Note this is a DIFFERENT confidential technology from the
    # workers' Intel TDX -- the paper is careful about this and so is this
    # script: "SEV-SNP names only the anchor nodes" (CLAUDE.md).
    # RESOLVED 2026-07-30: `gcloud compute instances create --help` lists the
    # accepted values as exactly SEV, SEV_SNP, and TDX, so SEV_SNP is the
    # correct spelling.
    --confidential-compute-type=SEV_SNP

    # RESOLVED 2026-07-30: SEV-SNP on N2D needs a third-generation EPYC or
    # newer. `gcloud compute zones describe` reports AMD Milan, Genoa, Rome,
    # and Turin available in each of us-central1-a, -b, and -c, so Milan is
    # requested explicitly rather than left to the zone default.
    "--min-cpu-platform=AMD Milan"

    # Confidential VMs cannot live-migrate.
    --maintenance-policy=TERMINATE

    # RESOLVED 2026-07-30: read out of the Compute API rather than the docs.
    # Listing every non-deprecated standard image and filtering on the
    # guestOsFeatures entry SEV_SNP_CAPABLE shows ubuntu-2404-lts-amd64 in
    # ubuntu-os-cloud advertises it. Reproduce with:
    #     gcloud compute images list --standard-images \
    #       --format="json(name,family,guestOsFeatures,deprecated.state)"
    # then keep images whose guestOsFeatures contains SEV_SNP_CAPABLE.
    #
    # Ubuntu is the HOST here, not the CCF platform. CCF 7.x publishes an
    # Azure Linux RPM built in mcr.microsoft.com/azurelinux/base/core and
    # there is no Azure Linux image on Google Cloud, so the ledger service
    # runs in a container on this host. The host therefore needs a container
    # runtime, not a matching distribution.
    --image-family=ubuntu-2404-lts-amd64
    --image-project=ubuntu-os-cloud

    # The ledger is small (a manifest digest, step, epoch per commit; an
    # admission record per recovery) but it must be durable.
    --boot-disk-size=100GB
    --boot-disk-type=pd-balanced

    # Cost backstop. If the session driving these nodes dies, the nodes stop
    # by themselves rather than running until somebody notices the bill. STOP
    # rather than DELETE so the ledger survives for inspection; the explicit
    # teardown in 90_teardown.sh is still what removes them. Override the
    # window with SEALPOINT_ANCHOR_MAX_RUN if a longer session is needed.
    "--max-run-duration=${SEALPOINT_ANCHOR_MAX_RUN:-8h}"
    --instance-termination-action=STOP
  )

  echo
  echo "--- ${name} (${zone}) ---"
  printf 'gcloud'
  printf ' %q' "${ARGS[@]}"
  printf '\n'

  if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
    echo "  (dry run -- not created)"
    continue
  fi
  gcloud "${ARGS[@]}"
done

sp_banner "Nodes created. The LEDGER SERVICE is not installed."

cat <<'EOF'
These are three empty confidential VMs. They are not yet a freshness anchor.
Standing up CCF or the Nimble endorser on them is the remaining integration
step and, per docs/plan.md, the one expected to cost the most engineering --
so this script stops here rather than inventing a deployment.

Read docs/notes.md before you start. The relevant facts:

  * CCF and Nimble BOTH document SEV-SNP deployment paths tested on Azure
    only. Google Cloud SEV-SNP bring-up -- the VCEK certificate chain and
    endorsement sourcing -- is UNVERIFIED and is recorded as this project's
    top technical risk. Budget real time; this is bring-up work, not
    configuration.

  * TEE_Aligned_Confidential_FSDP_wip.md suggests trying Nimble first if CCF
    resists, since its endorser is the smaller artifact.

  * sealpoint/ccf_anchor.py is the CLIENT half and its module docstring
    specifies EXACTLY the server-side contract the CCF application must
    satisfy:
        POST /app/sealpoint/records
        GET  /app/sealpoint/records?from=<seqno>&to=<seqno>
    alongside the standard GET /app/tx and GET /app/receipt. That
    application (TypeScript or C++) is unwritten.

  * That client has never run against a live service, and its FULL receipt
    verification -- walking the Merkle proof to the root, checking the node
    signature, chaining the node certificate to the PINNED service identity
    -- is NOT IMPLEMENTED. It currently fails closed on structural checks
    only. No security claim in the paper may rest on it until it is.

Two things to record when the service is up, because the paper needs them:

  1. The service identity and governance digest. These get PINNED in the
     measured worker image and required by the Cloud KMS allow policy --
     that pinning is what closes the cloned-ledger equivocation attack, and
     an unpinned anchor is not the system the paper describes.

  2. Append + receipt-verification latency, measured. Every anchor number
     currently in results_raw/ comes from LocalFileAnchor, a local-file test
     double, and is a LOWER BOUND that must never be reported as an anchor
     latency.
EOF
