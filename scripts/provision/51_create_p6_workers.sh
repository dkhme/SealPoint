#!/usr/bin/env bash
# SealPoint testbed, step 41: two Intel TDX confidential VMs, one per
# principal, for the P6 key-release validation.
#
# WHY TWO, AND WHY ONE SERVICE ACCOUNT EACH
# -----------------------------------------
# The observable being produced is "two distinct principals each released
# K_J", which is what corroborates the two-trust-domain half of claim C1.
# Two VMs sharing the project default compute service account would appear in
# the Cloud KMS Data Access log as ONE identity, and the claim would rest on
# nothing a referee could check. So each VM runs as its own service account,
# created by 50_p6_kms.sh and granted cryptoKeyDecrypter at the key.
#
# WHY c3 AND TDX RATHER THAN THE n2d SEV-SNP MACHINES THE ANCHOR USES
# -------------------------------------------------------------------
# The paper's workers are Intel TDX trust domains (the anchor nodes are the
# SEV-SNP ones), and only a TDX guest exposes the configfs-tsm quote that
# sealpoint/attestation.py reads. c3-standard-4 with
# --confidential-compute-type=TDX was confirmed to expose it on 2026-07-30.
# These are small general-purpose instances standing in for the a3-highgpu-1g
# workers on the key-release path only; nothing measured here is a GPU number,
# and creating H100s needs a separate go-ahead.
#
# COST AND BACKSTOP
# -----------------
# c3-standard-4 is about USD 0.19 per hour on demand, so the pair costs well
# under a dollar for this validation. --max-run-duration is a backstop against
# a lost session, and the action is STOP rather than DELETE on purpose: DELETE
# would destroy the evidence the run exists to produce.
#
# SSH needs no new firewall rule in this project: default-allow-ssh already
# permits tcp:22.
set -euo pipefail

PROJECT="${SEALPOINT_PROJECT:-PROJECT_ID}"
ZONE="${SEALPOINT_P6_ZONE:-us-central1-a}"
MACHINE="${SEALPOINT_P6_MACHINE:-c3-standard-4}"
MAX_RUN="${SEALPOINT_P6_MAX_RUN:-3h}"
WORKERS=(a b)

for W in "${WORKERS[@]}"; do
  NAME="sealpoint-p6-$W"
  echo "=== creating $NAME ==="
  gcloud compute instances create "$NAME" \
    --project="$PROJECT" \
    --zone="$ZONE" \
    --machine-type="$MACHINE" \
    --confidential-compute-type=TDX \
    --maintenance-policy=TERMINATE \
    --image-family=ubuntu-2404-lts-amd64 \
    --image-project=ubuntu-os-cloud \
    --boot-disk-size=32GB \
    --boot-disk-type=pd-balanced \
    --service-account="sealpoint-worker-$W@${PROJECT}.iam.gserviceaccount.com" \
    --scopes=https://www.googleapis.com/auth/cloud-platform \
    --max-run-duration="$MAX_RUN" \
    --instance-termination-action=STOP \
    --labels=owner=sealpoint,purpose=p6-keyrelease
done

echo "=== created ==="
gcloud compute instances list --project="$PROJECT" \
  --filter="name~sealpoint-p6" \
  --format="table(name,zone,machineType.basename(),status,confidentialInstanceConfig.confidentialInstanceType,serviceAccounts[0].email)"

cat <<'NEXT'

Next: install the two apt packages the release path needs (no pip, so no
virtualenv on the instance), ship the package, and run 52_p6_release.py.

    sudo apt-get update -qq
    sudo apt-get install -y -qq python3-google-auth python3-requests
NEXT
