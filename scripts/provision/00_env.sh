#!/usr/bin/env bash
# SealPoint testbed -- shared environment. SOURCED by every other script:
#
#     source "$(dirname "$0")/00_env.sh"
#
# It defines nothing it cannot validate and hardcodes no project ID and no
# bucket name. Everything tenant-specific comes from the environment; an
# unset required variable is a hard error with an explanation, never a
# silent default that creates a paid resource in the wrong project.
#
# Required in your environment:
#     SEALPOINT_PROJECT   Google Cloud project ID
#     SEALPOINT_BUCKET    Cloud Storage bucket name (globally unique, no gs://)
# Optional:
#     SEALPOINT_ZONE      worker zone; default below
#     SEALPOINT_PREFIX    resource-name prefix; default "sealpoint"
#     SEALPOINT_ANCHOR_ZONES  comma-separated; default = 3 zones of the
#                             worker's region (see 30_create_anchor.sh)
#
# Example:
#     export SEALPOINT_PROJECT=my-project-1234
#     export SEALPOINT_BUCKET=my-sealpoint-ckpt-eu
#     export SEALPOINT_ZONE=europe-west4-c

set -euo pipefail

# --------------------------------------------------------------------------
# Platform facts. These come from docs/notes.md, where they were verified
# against Google Cloud documentation on 2026-07-28. Do not "improve" them
# from memory -- re-verify against the docs and update docs/notes.md first.
#
#   a3-highgpu-1g : Intel TDX, 1x H100 80GB SXM, 26 vCPU, 234 GB, 25 Gbps
#   provisioning  : Spot or flex-start ONLY. There is NO on-demand
#                   confidential A3. This is a platform constraint, not a
#                   budget choice.
#   zones         : confidential A3 exists in exactly these three zones and
#                   nowhere else.
# --------------------------------------------------------------------------
SEALPOINT_ELIGIBLE_ZONES=(
  europe-west4-c
  us-central1-a
  us-east5-a
)

# Default worker zone. us-central1-a is the default only because
# TEE_Aligned_Confidential_FSDP_wip.md prefers it on price and keeps the
# other two as capacity fallbacks -- capacity, not price, is the binding
# constraint here, so expect to try all three.
: "${SEALPOINT_ZONE:=us-central1-a}"
: "${SEALPOINT_PREFIX:=sealpoint}"

WORKER_MACHINE_TYPE="a3-highgpu-1g"

# The freshness anchor: three small n2d AMD SEV-SNP confidential VMs
# (docs/notes.md, "Primitive choices"). Google Cloud publishes no managed
# confidential-ledger service, so self-hosting is forced, not preferred.
# VERIFY: the minimum n2d shape that supports SEV-SNP, and whether SEV-SNP
# on N2D requires a --min-cpu-platform setting. Check
# https://cloud.google.com/confidential-computing/confidential-vm/docs/supported-configurations
# before running 30_create_anchor.sh; n2d-standard-2 is a guess at "small",
# not a verified minimum.
ANCHOR_MACHINE_TYPE="n2d-standard-2"
ANCHOR_NODE_COUNT=3

# --------------------------------------------------------------------------
# Required variables
# --------------------------------------------------------------------------
_sp_require() {
  local name="$1" hint="$2"
  if [[ -z "${!name:-}" ]]; then
    echo "ERROR: ${name} is not set." >&2
    echo "       ${hint}" >&2
    echo "       Nothing is hardcoded in these scripts on purpose: a wrong" >&2
    echo "       project or bucket here creates paid resources somewhere" >&2
    echo "       you did not intend." >&2
    return 1
  fi
}

_sp_require SEALPOINT_PROJECT \
  'export SEALPOINT_PROJECT=<your-gcp-project-id>'
_sp_require SEALPOINT_BUCKET \
  'export SEALPOINT_BUCKET=<globally-unique-bucket-name>   # no gs:// prefix'

PROJECT="${SEALPOINT_PROJECT}"
BUCKET="${SEALPOINT_BUCKET#gs://}"   # tolerate a gs:// prefix, strip it
ZONE="${SEALPOINT_ZONE}"

# --------------------------------------------------------------------------
# Validate the zone against the eligible list. A typo'd zone would otherwise
# fail deep inside 20_create_worker.sh with a confusing quota error.
# --------------------------------------------------------------------------
_sp_zone_ok=0
for _z in "${SEALPOINT_ELIGIBLE_ZONES[@]}"; do
  [[ "${ZONE}" == "${_z}" ]] && _sp_zone_ok=1
done
if [[ "${_sp_zone_ok}" -ne 1 ]]; then
  echo "ERROR: SEALPOINT_ZONE='${ZONE}' is not a confidential-A3 zone." >&2
  echo "       Confidential a3-highgpu-1g exists in ONLY these three zones" >&2
  echo "       (docs/notes.md, verified 2026-07-28):" >&2
  printf '         %s\n' "${SEALPOINT_ELIGIBLE_ZONES[@]}" >&2
  exit 1
fi
unset _sp_zone_ok _z

# Region is the zone minus its trailing "-<letter>".
REGION="${ZONE%-*}"

# Anchor zones: by default three zones of the WORKER'S region, because
# cross-zone placement is the mitigation for the anchor's own
# state-continuity recursion (see the paper's Discussion) while keeping the
# fleet-to-anchor round trip inside one region.
# VERIFY: that zones -b and -c of ${REGION} exist and offer n2d SEV-SNP.
#     gcloud compute zones list --filter="region:( ${REGION} )"
if [[ -n "${SEALPOINT_ANCHOR_ZONES:-}" ]]; then
  IFS=',' read -r -a ANCHOR_ZONES <<< "${SEALPOINT_ANCHOR_ZONES}"
else
  ANCHOR_ZONES=("${REGION}-a" "${REGION}-b" "${REGION}-c")
fi
if [[ "${#ANCHOR_ZONES[@]}" -ne "${ANCHOR_NODE_COUNT}" ]]; then
  echo "ERROR: need exactly ${ANCHOR_NODE_COUNT} anchor zones, got" \
       "${#ANCHOR_ZONES[@]} (${ANCHOR_ZONES[*]})." >&2
  echo "       The anchor is a three-node service; two nodes is a different" >&2
  echo "       fault model than the paper argues." >&2
  exit 1
fi

# --------------------------------------------------------------------------
# Resource names. Derived, never hardcoded, so a second person can run this
# in a second project with a different SEALPOINT_PREFIX and not collide.
# The testbed is TWO workers: docs/notes.md and Section 8 both record that
# no multi-GPU confidential shape exists, so two instances is the smallest
# configuration that exercises sharding at all.
# --------------------------------------------------------------------------
WORKER_COUNT=2
WORKER_NAMES=()
for i in $(seq 0 $((WORKER_COUNT - 1))); do
  WORKER_NAMES+=("${SEALPOINT_PREFIX}-worker-${i}")
done

ANCHOR_NAMES=()
for i in $(seq 0 $((ANCHOR_NODE_COUNT - 1))); do
  ANCHOR_NAMES+=("${SEALPOINT_PREFIX}-anchor-${i}")
done

# --------------------------------------------------------------------------
# Preflight: is gcloud present and pointed at something?
# --------------------------------------------------------------------------
if ! command -v gcloud >/dev/null 2>&1; then
  echo "ERROR: gcloud not found on PATH." >&2
  echo "       Run these from Cloud Shell, or install the Google Cloud CLI." >&2
  exit 1
fi

sp_banner() {
  echo
  echo "=============================================================="
  echo "  $*"
  echo "=============================================================="
}

# Print the resolved configuration whenever this file is sourced, so every
# script's log opens with exactly what it is about to act on.
sp_banner "SealPoint testbed configuration"
cat <<EOF
  project            : ${PROJECT}
  worker zone        : ${ZONE}        (region ${REGION})
  worker machine type: ${WORKER_MACHINE_TYPE}  (Intel TDX, 1x H100 80GB)
  workers            : ${WORKER_NAMES[*]}
  anchor machine type: ${ANCHOR_MACHINE_TYPE}  (AMD SEV-SNP)
  anchor nodes       : ${ANCHOR_NAMES[*]}
  anchor zones       : ${ANCHOR_ZONES[*]}
  bucket             : gs://${BUCKET}   (location ${REGION})
EOF
echo
