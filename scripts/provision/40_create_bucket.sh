#!/usr/bin/env bash
# SealPoint testbed, step 40: create the Cloud Storage bucket.
#
# This bucket is the ADVERSARY'S DOMAIN in the paper's threat model. It is
# trusted for nothing: everything placed in it is ciphertext, or a manifest
# whose digest lives in the anchor. The adversarial harness "is" the
# operator and mutates the store directly -- restoring old objects,
# deleting shards, swapping manifest pointers -- to exercise every refusal
# path. So the security posture of this bucket is not what protects the
# checkpoints; SealPoint is. Configure it sensibly anyway.
#
# It is created in the FLEET'S REGION (${REGION}, derived from the worker
# zone) because RQ1's upload term is measured against the instance's
# 25 Gbps interface, and a cross-region bucket would measure the WAN
# instead of the thing the paper claims to measure.
#
# Set SEALPOINT_DRY_RUN=1 to print the command without creating anything.

set -euo pipefail
source "$(dirname "$0")/00_env.sh"

sp_banner "Step 40: create bucket gs://${BUCKET} in ${REGION}"
echo "About to create a regional Cloud Storage bucket in the same region as"
echo "the worker fleet. Storage costs are noise beside the H100 line, but"
echo "the DATA in it is the paper's raw evidence -- do not delete it"
echo "casually (90_teardown.sh asks before it does)."
echo

# Idempotent: bucket names are globally unique, so an existing bucket is
# either yours (fine) or someone else's (a name collision you must resolve).
if gcloud storage buckets describe "gs://${BUCKET}" \
      --project="${PROJECT}" >/dev/null 2>&1; then
  echo "Bucket gs://${BUCKET} already exists and is visible to you."
  gcloud storage buckets describe "gs://${BUCKET}" \
      --project="${PROJECT}" \
      --format="value(name,location,locationType,uniformBucketLevelAccess)"
  echo
  echo "If its location is not ${REGION}, DO NOT USE IT for RQ1's upload"
  echo "measurement -- you would be measuring cross-region transfer."
  exit 0
fi

ARGS=(
  storage buckets create "gs://${BUCKET}"
  --project="${PROJECT}"
  --location="${REGION}"

  # Uniform bucket-level access: no per-object ACLs. Simpler to reason
  # about, and the paper's access story is the KMS allow policy gated on
  # attestation, not object ACLs.
  --uniform-bucket-level-access

  # VERIFY: whether you want --public-access-prevention here. It is
  #         normally desirable, but confirm the current flag name for your
  #         gcloud version:
  #             gcloud storage buckets create --help | grep -i public
  # --public-access-prevention
)

sp_banner "The command"
printf 'gcloud'
printf ' %q' "${ARGS[@]}"
printf '\n\n'

if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
  echo "SEALPOINT_DRY_RUN=1 -- not creating anything. Exiting."
  exit 0
fi

gcloud "${ARGS[@]}"

sp_banner "Bucket created."

cat <<EOF
Use it from the benchmark with:

    export SEALPOINT_BUCKET=${BUCKET}
    python -m sealpoint.bench.cloud_commit --reps 5 --shards 32 \\
        --gcs-bucket "\$SEALPOINT_BUCKET" --gcs-project "${PROJECT}"

Without --gcs-bucket, cloud_commit.py falls back to LocalDirStore, labels
every upload line [LocalDirStore <path>], and says in its caveats that the
figure is local filesystem I/O and must never be reported as a Cloud
Storage measurement. It will not lie to you, but it will also not stop you
-- so pass the bucket.

Access from the instance: the worker needs permission to read and write
this bucket. VERIFY how you want to grant it -- an attached service account
with a storage role is the usual answer, but the paper's actual design
gates the JOB KEY (not bucket access) on attestation via Workload Identity
Pool federation into a Cloud KMS allow policy. Bucket IAM and the
attestation-gated key release are two different mechanisms; do not conflate
them, and note that NONE of the attestation/KMS path is set up by these
scripts.
EOF
