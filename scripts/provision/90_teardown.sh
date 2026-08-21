#!/usr/bin/env bash
# SealPoint testbed, step 90: tear it all down.
#
#   *** RUN THIS. LEAVING CONFIDENTIAL H100s RUNNING IS HOW A CREDIT ***
#   *** BUDGET DISAPPEARS. flex-start will happily run for 7 days.   ***
#
# Deletes, in this order:
#     1. the two a3-highgpu-1g workers        (the expensive thing)
#     2. the three n2d SEV-SNP anchor nodes
#     3. optionally, the Cloud Storage bucket AND ITS CONTENTS
#
# The bucket is a SEPARATE, second confirmation because it holds the raw
# evidence for the paper. Deleting instances is reversible (recreate them);
# deleting measured data is not.
#
# Usage:
#     ./90_teardown.sh                 # interactive, asks before each stage
#     ./90_teardown.sh --yes           # skip the instance confirmation
#                                      # (the bucket ALWAYS asks)
#
# Set SEALPOINT_DRY_RUN=1 to see what would be deleted and delete nothing.

set -euo pipefail
source "$(dirname "$0")/00_env.sh"

ASSUME_YES=0
[[ "${1:-}" == "--yes" ]] && ASSUME_YES=1

sp_banner "Step 90: TEARDOWN"

# --------------------------------------------------------------------------
# Enumerate first. Confirming a deletion you cannot see the scope of is not
# a confirmation.
# --------------------------------------------------------------------------
FOUND_WORKERS=()
FOUND_ANCHORS=()

for name in "${WORKER_NAMES[@]}"; do
  if gcloud compute instances describe "${name}" \
        --project="${PROJECT}" --zone="${ZONE}" >/dev/null 2>&1; then
    FOUND_WORKERS+=("${name}")
  fi
done

for i in $(seq 0 $((ANCHOR_NODE_COUNT - 1))); do
  name="${ANCHOR_NAMES[$i]}"
  zone="${ANCHOR_ZONES[$i]}"
  if gcloud compute instances describe "${name}" \
        --project="${PROJECT}" --zone="${zone}" >/dev/null 2>&1; then
    FOUND_ANCHORS+=("${name}:${zone}")
  fi
done

BUCKET_EXISTS=0
if gcloud storage buckets describe "gs://${BUCKET}" \
      --project="${PROJECT}" >/dev/null 2>&1; then
  BUCKET_EXISTS=1
fi

echo "About to delete, in project ${PROJECT}:"
echo
if [[ "${#FOUND_WORKERS[@]}" -gt 0 ]]; then
  echo "  WORKERS (${WORKER_MACHINE_TYPE}, zone ${ZONE}) -- the expensive ones:"
  printf '    - %s\n' "${FOUND_WORKERS[@]}"
else
  echo "  WORKERS: none found."
fi
echo
if [[ "${#FOUND_ANCHORS[@]}" -gt 0 ]]; then
  echo "  ANCHOR NODES (${ANCHOR_MACHINE_TYPE}):"
  printf '    - %s\n' "${FOUND_ANCHORS[@]}"
else
  echo "  ANCHOR NODES: none found."
fi
echo
if [[ "${BUCKET_EXISTS}" -eq 1 ]]; then
  echo "  BUCKET: gs://${BUCKET}  (asked about SEPARATELY, below)"
else
  echo "  BUCKET: gs://${BUCKET} not found."
fi
echo

echo "NOT deleted by this script (it did not create them):"
echo "  - the two workers may have been created under names other than the"
echo "    defaults; check with:"
echo "      gcloud compute instances list --project=${PROJECT}"
echo "  - any Cloud KMS keys, Workload Identity Pool providers, service"
echo "    accounts, or firewall rules you set up for the attestation path."
echo "  - quota grants (they are not resources and cost nothing idle)."
echo

if [[ "${#FOUND_WORKERS[@]}" -eq 0 && "${#FOUND_ANCHORS[@]}" -eq 0 \
      && "${BUCKET_EXISTS}" -eq 0 ]]; then
  echo "Nothing to do."
  exit 0
fi

# --------------------------------------------------------------------------
# Confirmation 1 -- instances
# --------------------------------------------------------------------------
if [[ "${#FOUND_WORKERS[@]}" -gt 0 || "${#FOUND_ANCHORS[@]}" -gt 0 ]]; then
  if [[ "${ASSUME_YES}" -ne 1 ]]; then
    read -r -p "Delete the instances listed above? Type 'yes' to confirm: " reply
    if [[ "${reply}" != "yes" ]]; then
      echo "Aborted. Instances left running -- they are still costing money."
      exit 1
    fi
  fi

  for name in "${FOUND_WORKERS[@]}"; do
    echo "Deleting worker ${name} in ${ZONE}..."
    if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
      echo "  (dry run)"
    else
      gcloud compute instances delete "${name}" \
          --project="${PROJECT}" --zone="${ZONE}" --quiet
    fi
  done

  for entry in "${FOUND_ANCHORS[@]}"; do
    name="${entry%%:*}"
    zone="${entry##*:}"
    echo "Deleting anchor node ${name} in ${zone}..."
    if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
      echo "  (dry run)"
    else
      gcloud compute instances delete "${name}" \
          --project="${PROJECT}" --zone="${zone}" --quiet
    fi
  done
fi

# --------------------------------------------------------------------------
# Confirmation 2 -- the bucket. ALWAYS asks, even with --yes.
# --------------------------------------------------------------------------
if [[ "${BUCKET_EXISTS}" -eq 1 ]]; then
  sp_banner "The bucket is a separate decision"
  cat <<EOF
gs://${BUCKET} holds sealed checkpoints and, if you ran the benchmarks
against it, the raw evidence behind RQ1's upload numbers. Instances are
cheap to recreate; measured data is not. An idle bucket costs cents.

Deleting it removes ALL OBJECTS IN IT, irreversibly.
EOF
  echo
  read -r -p "Delete gs://${BUCKET} and everything in it? Type 'DELETE' exactly: " reply
  if [[ "${reply}" != "DELETE" ]]; then
    echo "Bucket kept. Good instinct."
  else
    if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
      echo "  (dry run -- would empty and delete gs://${BUCKET})"
    else
      echo "Emptying gs://${BUCKET}..."
      # --recursive over the bucket root removes the objects; the bucket
      # itself must be empty before it can be deleted.
      gcloud storage rm --recursive "gs://${BUCKET}/**" --quiet || \
        echo "  (nothing to remove, or already empty)"
      echo "Deleting the bucket..."
      gcloud storage buckets delete "gs://${BUCKET}" \
          --project="${PROJECT}" --quiet
    fi
  fi
fi

sp_banner "Teardown finished -- now VERIFY it"

cat <<EOF
Do not trust this script's word for it. Confirm nothing is running:

    gcloud compute instances list --project=${PROJECT}
    gcloud storage buckets list --project=${PROJECT}

And check billing. A confidential H100 you forgot about does not appear in
this script's output if it was created under a name these scripts do not
know.
EOF
