#!/usr/bin/env bash
# SealPoint testbed, step 40: the Cloud KMS custody of K_J, plus the two
# principals and the audit logging that make a release observable (P6).
#
# WHAT THIS BUILDS, AND WHAT IT DELIBERATELY DOES NOT
# ---------------------------------------------------
# It builds the custody boundary: K_J exists as ciphertext under a Cloud KMS
# key, and only a principal Cloud KMS accepts can unwrap it. It does NOT
# build an attestation gate. See sealpoint/keyrelease.py for why a bare TDX
# VM on Google Cloud cannot obtain a token a workload identity pool would
# accept, and docs/HANDOFF_p6.md for the supervisor decision (option C) that
# descoped it. The principals below are ordinary service accounts.
#
# THREE THINGS HERE ARE ORDER-SENSITIVE OR IRREVERSIBLE. READ BEFORE RUNNING.
#
# 1.  AUDIT LOGGING MUST BE ON BEFORE ANY DECRYPT, or the releases leave no
#     evidence. Cloud KMS Decrypt is a DATA_READ operation and Data Access
#     logs are OFF by default. There is no per-keyring audit setting, so this
#     is a PROJECT-level IAM policy change: on shared infrastructure, snapshot
#     the policy first, add only the auditConfigs block, and verify by diff
#     that no binding moved. This script does exactly that and refuses to
#     continue if the diff is not clean.
#
#     Turning it back off is NOT symmetric with turning it on. A policy file
#     that simply omits auditConfigs leaves the existing configuration in
#     place, because gcloud derives the update mask from the fields present in
#     the file: the call succeeds and changes nothing. Removal needs an
#     explicit empty list. 53_p6_teardown.sh does that and reads the policy
#     back, because an exit code of 0 is not evidence.
#
# 2.  A KMS KEYRING AND A CRYPTO KEY CANNOT BE DELETED. Google Cloud allows
#     destroying key VERSIONS and disabling a key, but the keyring and the key
#     resource are permanent. Teardown therefore destroys the key version,
#     which stops the billing (an active software key version is about USD
#     0.06 per month; a destroyed one is not billed) and leaves an inert
#     empty shell. A teardown report must say that rather than claim the
#     keyring was removed.
#
# 3.  THE PLAINTEXT K_J MUST NOT SURVIVE THIS SCRIPT. It is generated, wrapped,
#     reduced to sha256(K_J), and removed. Only the ciphertext and that digest
#     are kept. The digest is the pin sealpoint/keyrelease.py checks released
#     material against, so a substituted ciphertext cannot pass unnoticed.
#     Neither the plaintext nor the ciphertext belongs in the repository.
set -euo pipefail

PROJECT="${SEALPOINT_PROJECT:-PROJECT_ID}"
LOCATION="${SEALPOINT_KMS_LOCATION:-us-central1}"
KEYRING="${SEALPOINT_KEYRING:-sealpoint-p6}"
KEY="${SEALPOINT_KEY:-job-kek}"
JOB_ID="${SEALPOINT_JOB_ID:-sealpoint-p6}"
OUT="${SEALPOINT_P6_DIR:-$HOME/sealpoint-p6}"
WORKERS=(a b)

mkdir -p "$OUT"
cd "$OUT"

echo "=== 1. enable Cloud KMS DATA_READ audit logs (before any decrypt) ==="
gcloud projects get-iam-policy "$PROJECT" --format=json > iam_before.json
if [ "$(jq 'has("auditConfigs")' iam_before.json)" = "true" ]; then
  echo "NOTE: the project already has auditConfigs. Merge by hand rather than"
  echo "      overwriting: another team may depend on an existing entry."
  jq '.auditConfigs' iam_before.json
  exit 1
fi
jq '. + {auditConfigs: [{service: "cloudkms.googleapis.com",
         auditLogConfigs: [{logType: "DATA_READ"}]}]}' \
   iam_before.json > iam_with_audit.json
# Prove the only difference is the added block, BEFORE writing it.
diff <(jq -S 'del(.auditConfigs)' iam_before.json) \
     <(jq -S 'del(.auditConfigs)' iam_with_audit.json) \
  || { echo "REFUSING: the proposed policy changes more than auditConfigs"; \
       exit 1; }
gcloud projects set-iam-policy "$PROJECT" iam_with_audit.json >/dev/null
gcloud projects get-iam-policy "$PROJECT" --format=json > iam_after.json
diff <(jq -S '.bindings' iam_before.json) <(jq -S '.bindings' iam_after.json) \
  && echo "bindings unchanged: $(jq '.bindings|length' iam_after.json) intact"

echo "=== 2. keyring and symmetric software key ==="
gcloud kms keyrings create "$KEYRING" --location="$LOCATION" \
  --project="$PROJECT" 2>&1 | tail -1 || true
gcloud kms keys create "$KEY" --location="$LOCATION" --keyring="$KEYRING" \
  --purpose=encryption --protection-level=software --project="$PROJECT" \
  2>&1 | tail -1 || true

echo "=== 3. wrap a fresh K_J, keep only the ciphertext and its digest ==="
printf '%s' "$JOB_ID" > aad.bin        # the wrap is bound to this job
head -c 32 /dev/urandom > kj.bin
gcloud kms encrypt --location="$LOCATION" --keyring="$KEYRING" --key="$KEY" \
  --project="$PROJECT" --plaintext-file=kj.bin --ciphertext-file=kj.wrapped \
  --additional-authenticated-data-file=aad.bin
shasum -a 256 kj.bin | cut -d' ' -f1 > kj.sha256
rm -f kj.bin
echo "wrapped K_J: $(wc -c < kj.wrapped) bytes; sha256(K_J) pinned in kj.sha256"
test ! -f kj.bin

echo "=== 4. one service account per worker, so a release names a principal ==="
# Distinct principals are the whole observable: two ranks sharing the default
# compute service account would appear in the audit log as one identity, and
# the two-domain claim would rest on nothing checkable.
for W in "${WORKERS[@]}"; do
  gcloud iam service-accounts create "sealpoint-worker-$W" \
    --display-name="SealPoint P6 worker $W" --project="$PROJECT" 2>&1 | tail -1 \
    || true
done

echo "=== 5. least privilege: decrypter only, at the key ==="
# cryptoKeyDecrypter, NOT cryptoKeyEncrypterDecrypter: a worker needs to
# unwrap K_J and has no reason to be able to wrap a new one.
for W in "${WORKERS[@]}"; do
  gcloud kms keys add-iam-policy-binding "$KEY" --location="$LOCATION" \
    --keyring="$KEYRING" --project="$PROJECT" \
    --member="serviceAccount:sealpoint-worker-$W@$PROJECT.iam.gserviceaccount.com" \
    --role="roles/cloudkms.cryptoKeyDecrypter" >/dev/null
done
gcloud kms keys get-iam-policy "$KEY" --location="$LOCATION" \
  --keyring="$KEYRING" --project="$PROJECT" --format=json | jq '.bindings'

echo "=== 6. probe the AAD binding rather than assume it ==="
# A wrong additional-authenticated-data value must fail. Cloud KMS answers
# INVALID_ARGUMENT, which is HTTP 400, which is why keyrelease.py counts 400
# as a refusal rather than as a transport error.
printf 'wrong-job' > aad_wrong.bin
if gcloud kms decrypt --location="$LOCATION" --keyring="$KEYRING" --key="$KEY" \
     --project="$PROJECT" --ciphertext-file=kj.wrapped \
     --plaintext-file=/dev/null \
     --additional-authenticated-data-file=aad_wrong.bin >/dev/null 2>&1; then
  echo "REFUSING: a wrong AAD decrypted, so the job binding is not real"
  exit 1
fi
echo "wrong AAD refused, as required"

echo "=== ready ==="
echo "key:     projects/$PROJECT/locations/$LOCATION/keyRings/$KEYRING/cryptoKeys/$KEY"
echo "wrapped: $OUT/kj.wrapped"
echo "pin:     $OUT/kj.sha256"
