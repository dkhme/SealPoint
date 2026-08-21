#!/usr/bin/env bash
# Time a confidential instance from `create` to SSH-ready.
#
# This is RQ2's denominator term, the one the paper withdrew the recovery
# ratio over on the grounds that it belongs to the platform. It does belong to
# the platform, which is a reason to attribute it carefully, not a reason to
# leave it unmeasured. SSH-ready is the honest end point: it is the first
# moment a recovering worker could begin doing anything, so it bounds
# provisioning from below without needing to model container pulls.
set -uo pipefail
NAME="$1"
KIND="${2:-a3}"          # a3 | n2d
KEEP="${3:-keep}"        # keep | delete
P=PROJECT_ID
Z=us-central1-a

COMMON=(--project="$P" --zone="$Z" --maintenance-policy=TERMINATE
        --provisioning-model=SPOT --instance-termination-action=STOP
        --max-run-duration=4h --scopes=cloud-platform)

if [ "$KIND" = "a3" ]; then
  ARGS=(compute instances create "$NAME" "${COMMON[@]}"
        --machine-type=a3-highgpu-1g --confidential-compute-type=TDX
        --image-family=ubuntu-accelerator-2404-amd64-with-nvidia-580
        --image-project=ubuntu-os-accelerator-images
        --boot-disk-size=200GB --boot-disk-type=pd-balanced
        --discard-local-ssds-at-termination-timestamp=true
        --local-ssd=interface=nvme --local-ssd=interface=nvme)
else
  ARGS=(compute instances create "$NAME" "${COMMON[@]}"
        --machine-type=n2d-standard-2 --confidential-compute-type=SEV_SNP
        --min-cpu-platform="AMD Milan"
        --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud
        --boot-disk-size=100GB --boot-disk-type=pd-balanced)
fi

T0=$(date +%s)
if ! gcloud "${ARGS[@]}" >/dev/null 2>"/tmp/prov_$NAME.err"; then
  echo "{\"name\":\"$NAME\",\"kind\":\"$KIND\",\"create_ok\":false,\"error\":\"$(tail -1 /tmp/prov_$NAME.err | tr -d '"' | head -c 300)\"}"
  exit 1
fi
T1=$(date +%s)

READY=""
for i in $(seq 1 60); do
  if gcloud compute ssh "$NAME" --project="$P" --zone="$Z" \
        --command="echo up" >/dev/null 2>&1; then
    READY=$(date +%s); break
  fi
  sleep 5
done
T2=${READY:-0}

if [ "$T2" = "0" ]; then
  echo "{\"name\":\"$NAME\",\"kind\":\"$KIND\",\"create_ok\":true,\"ssh_ready\":false,\"api_create_s\":$((T1-T0))}"
else
  echo "{\"name\":\"$NAME\",\"kind\":\"$KIND\",\"create_ok\":true,\"ssh_ready\":true,\"api_create_s\":$((T1-T0)),\"create_to_ssh_ready_s\":$((T2-T0))}"
fi

if [ "$KEEP" = "delete" ]; then
  EXTRA=()
  [ "$KIND" = "a3" ] && EXTRA=(--delete-disks=all)
  gcloud compute instances delete "$NAME" --project="$P" --zone="$Z" --quiet \
      "${EXTRA[@]}" >/dev/null 2>&1
fi
