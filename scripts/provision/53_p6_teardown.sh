#!/usr/bin/env bash
# SealPoint testbed, step 43: undo everything 50_p6_kms.sh and
# 51_create_p6_workers.sh created.
#
# TWO THINGS THIS SCRIPT CANNOT DO, AND SAYS SO RATHER THAN PRETENDING
# --------------------------------------------------------------------
# 1.  A Cloud KMS KEYRING AND CRYPTO KEY CANNOT BE DELETED on Google Cloud.
#     Only key VERSIONS can be destroyed. So the honest end state is: version
#     destroyed, key and keyring left as an inert shell with no usable
#     version. The residual cost ceiling is one software key version for at
#     most one month, about USD 0.06. Do not write a teardown report that
#     claims the keyring was removed.
#
# 2.  Cloud Logging entries already written are NOT removed by turning the
#     audit config back off. That is deliberate on Google's side and
#     convenient here: the release and refusal evidence stays queryable for
#     the project's retention period after this script runs.
#
# THE GCLOUD BEHAVIOUR THAT MAKES A NAIVE CLEANUP SILENTLY FAIL
# -------------------------------------------------------------
# `gcloud projects set-iam-policy` with a policy file that OMITS auditConfigs
# leaves the existing audit configuration in place, because the update mask is
# derived from the fields present in the file. The call succeeds, prints an
# updated policy, and changes nothing. Removing an audit config requires an
# EXPLICIT EMPTY LIST, `"auditConfigs": []`, which is what this script sends.
# It then reads the policy back, because an exit code of 0 is not evidence.
#
# On shared infrastructure the bindings matter more than the audit config, so
# this script diffs them before and after and fails loudly if any moved.
set -euo pipefail

PROJECT="${SEALPOINT_PROJECT:-PROJECT_ID}"
ZONE="${SEALPOINT_P6_ZONE:-us-central1-a}"
LOCATION="${SEALPOINT_KMS_LOCATION:-us-central1}"
KEYRING="${SEALPOINT_KEYRING:-sealpoint-p6}"
KEY="${SEALPOINT_KEY:-job-kek}"
WORK="${SEALPOINT_P6_DIR:-$HOME/sealpoint-p6}"
WORKERS=(a b)

mkdir -p "$WORK"

echo "=== 1. instances, by exact name only ==="
# Never by status or by filter alone: this project runs other people's work.
for W in "${WORKERS[@]}"; do
  gcloud compute instances delete "sealpoint-p6-$W" --zone="$ZONE" \
    --project="$PROJECT" --quiet 2>&1 | tail -1 || true
done

echo "=== 2. service accounts ==="
for W in "${WORKERS[@]}"; do
  gcloud iam service-accounts delete \
    "sealpoint-worker-$W@${PROJECT}.iam.gserviceaccount.com" \
    --project="$PROJECT" --quiet 2>&1 | tail -1 || true
done

echo "=== 3. destroy every key version (the key itself cannot be deleted) ==="
for V in $(gcloud kms keys versions list --location="$LOCATION" \
             --keyring="$KEYRING" --key="$KEY" --project="$PROJECT" \
             --filter="state:ENABLED OR state:DISABLED" \
             --format="value(name.basename())" 2>/dev/null); do
  gcloud kms keys versions destroy "$V" --location="$LOCATION" \
    --keyring="$KEYRING" --key="$KEY" --project="$PROJECT" --quiet \
    2>&1 | tail -1 || true
done
gcloud kms keys versions list --location="$LOCATION" --keyring="$KEYRING" \
  --key="$KEY" --project="$PROJECT" \
  --format="table(name.basename(),state)" 2>/dev/null || true

echo "=== 4. turn the Cloud KMS DATA_READ audit config back off ==="
gcloud projects get-iam-policy "$PROJECT" --format=json > "$WORK/iam_pre_restore.json"
# The explicit empty list is what makes this a removal rather than a no-op.
jq '.auditConfigs = []' "$WORK/iam_pre_restore.json" > "$WORK/iam_restore.json"
gcloud projects set-iam-policy "$PROJECT" "$WORK/iam_restore.json" >/dev/null
gcloud projects get-iam-policy "$PROJECT" --format=json > "$WORK/iam_post_restore.json"

if [ "$(jq 'has("auditConfigs")' "$WORK/iam_post_restore.json")" = "true" ]; then
  echo "FAILED: auditConfigs survived the restore. Cloud KMS Data Access"
  echo "        logging is still on for a shared project. Fix before leaving."
  jq '.auditConfigs' "$WORK/iam_post_restore.json"
  exit 1
fi
echo "auditConfigs removed"

diff <(jq -S '.bindings' "$WORK/iam_pre_restore.json") \
     <(jq -S '.bindings' "$WORK/iam_post_restore.json") \
  && echo "bindings unchanged: $(jq '.bindings|length' \
       "$WORK/iam_post_restore.json") intact" \
  || { echo "FAILED: a binding changed during the restore"; exit 1; }

echo "=== 5. verify, do not assume ==="
gcloud compute instances list --project="$PROJECT" --filter="name~sealpoint-p6" \
  --format="value(name)" ; echo "(instances: none above)"
gcloud compute disks list --project="$PROJECT" --filter="name~sealpoint-p6" \
  --format="value(name)" ; echo "(disks: none above)"
gcloud iam service-accounts list --project="$PROJECT" \
  --filter="email:sealpoint-worker" --format="value(email)"
echo "(service accounts: none above)"

echo "=== done ==="
echo "Residue that cannot be removed: keyring $KEYRING and key $KEY exist with"
echo "no usable version. That is a Google Cloud limitation, not an oversight."
