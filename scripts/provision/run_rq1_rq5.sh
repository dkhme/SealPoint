#!/usr/bin/env bash
# On-instance runner for the funded SealPoint measurement (RQ1 + RQ5 + free
# CPU-side piggybacks). Meant to be fed to the instance over SSH stdin:
#
#   gcloud compute ssh <instance> --zone=<zone> --command='bash -s' \
#     < scripts/provision/run_rq1_rq5.sh
#
# Prerequisites on the instance (see docs/HANDOFF_run1.md):
#   - the repo source shipped to ~/sealpoint_src.tgz by scp (the repo is
#     PRIVATE, so a plain git clone on the instance fails; ship it instead);
#   - passwordless sudo (default on the accelerator image);
#   - SEALPOINT_BUCKET and SEALPOINT_PROJECT exported before invoking.
#
# This script is idempotent: a re-run reuses ~/venv and the installed torch.
set -eo pipefail
: "${SEALPOINT_BUCKET:?export SEALPOINT_BUCKET before running}"
: "${SEALPOINT_PROJECT:?export SEALPOINT_PROJECT before running}"
cd ~

echo "=== [1/7] extract shipped source ==="
rm -rf SealPoint
# macOS-produced tarballs carry apple xattrs that make GNU tar warn+exit1;
# that is not a real error, so tolerate it and verify by file existence.
tar xzf ~/sealpoint_src.tgz -C ~ 2>/dev/null || true
test -f ~/SealPoint/sealpoint/bench/cloud_commit.py || { echo "EXTRACT FAILED"; exit 1; }
cd ~/SealPoint
echo "extract OK"

echo "=== [2/7] venv + deps ==="
if ! python3 -c "import ensurepip" 2>/dev/null; then
  # the ubuntu-accelerator image ships without python3-venv
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3.12-venv 2>&1 | tail -2
fi
python3 -c "import ensurepip" 2>/dev/null || { echo "FATAL: ensurepip missing"; exit 1; }
if [ ! -f ~/venv/bin/activate ] || ! ~/venv/bin/python -c "import sys" 2>/dev/null; then
  rm -rf ~/venv && python3 -m venv ~/venv
fi
. ~/venv/bin/activate
python -m pip install -q --upgrade pip
if ! python -c "import torch" 2>/dev/null; then
  python -m pip install -q numpy "cryptography==49.0.0" google-cloud-storage requests "pytest==9.1.1"
  # plain torch==2.13.0 is the CUDA build on Linux x86_64; the +cpu pin in
  # requirements.txt is a local-dev artifact, so install it separately.
  python -m pip install -q torch==2.13.0
fi

echo "=== [3/7] confidential GPU ready-state (CRITICAL: else CUDA error 802) ==="
# On a confidential a3-highgpu-1g the H100 boots in CC "not-ready" state and
# CUDA fails until the ready state is set. This resolves the runbook Step 3 VERIFY.
sudo nvidia-smi -pm 1 | tail -1
sudo nvidia-smi conf-compute -srs 1 || true
sudo nvidia-smi conf-compute -grs

echo "=== [4/7] CUDA gate (abort rather than measure nothing) ==="
python - <<'PY'
import torch, sys
ok = torch.cuda.is_available()
print("CUDA_AVAILABLE", ok, "| DEV", (torch.cuda.get_device_name(0) if ok else "none"))
sys.exit(0 if ok else 3)
PY

echo "=== [5/7] RQ1 (reps 5, shards 32, real bucket) ==="
python -m sealpoint.bench.cloud_commit \
  --reps 5 --shards 32 \
  --gcs-bucket "$SEALPOINT_BUCKET" --gcs-project "$SEALPOINT_PROJECT" --gcs-prefix rq1/ \
  --out results_raw/cloud_commit_gcp.json 2>&1 | tail -65

echo "=== [6/7] RQ5 (windows 30,120, reps 5, real bucket) ==="
python -m sealpoint.bench.cloud_commit \
  --rq5 --rq5-windows 30,120 --rq5-reps 5 \
  --gcs-bucket "$SEALPOINT_BUCKET" --gcs-project "$SEALPOINT_PROJECT" --gcs-prefix rq5/ \
  --out results_raw/cloud_commit_rq5_gcp.json 2>&1 | tail -55

echo "=== [7/7] free CPU-side piggybacks + adversarial (no paid-GPU dependency) ==="
python -m sealpoint.bench.commit_cost --mb 256 --shards 8 --reps 5 --out results_raw/commit_cost_gcp.json 2>&1 | tail -4
python -m sealpoint.bench.ablations --reps 5 --out results_raw/ablations_gcp.json 2>&1 | tail -4
python -m sealpoint.bench.manifest_scaling --reps 5 --out results_raw/manifest_scaling_gcp.json 2>&1 | tail -4
python scripts/probe_seal_parallelism.py > results_raw/probe_seal_parallelism_gcp.txt 2>&1 || echo "probe failed (nonfatal)"
python -m sealpoint.adversarial.harness 2>&1 | tail -4 || true
# copy, do not move: keep the committed adversarial_results.json untouched
[ -f results_raw/adversarial_results.json ] && cp results_raw/adversarial_results.json results_raw/adversarial_results_gcp.json

echo "=== provenance cuda flags (both must show cuda_available True) ==="
for f in cloud_commit_gcp cloud_commit_rq5_gcp; do
python - "$f" <<'PY'
import json,sys
f=sys.argv[1]
d=json.load(open(f"results_raw/{f}.json"))
gpu=(d.get("provenance") or {}).get("gpu",{})
print(f, "cuda_available=", gpu.get("cuda_available"),
      "device_count=", gpu.get("cuda_device_count"),
      "cc_mode=", gpu.get("cc_mode"))
PY
done
echo "=== outputs written ==="
ls -la results_raw/*_gcp.* 2>&1
echo "=== RUN1 DONE ==="
