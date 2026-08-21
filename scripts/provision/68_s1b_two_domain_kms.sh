#!/usr/bin/env bash
# S1b: the two-trust-domain anchored commit, five independent episodes.
#
#   ./s1b_distributed.sh <node_rank> <master_ip> [kms|bench]
#
# Run on BOTH instances, rank 0 first. Each episode is a separate invocation with
# its own job identity and its own object prefix, for the reason the re-admission
# drills use separate identities: recovery selects the newest commit record in the
# receipt-proven prefix WITHOUT filtering by job, so a shared namespace makes a
# refusal diagnosis ambiguous.
#
# WHAT THE KEY SOURCE CHANGES, AND WHY IT IS WORTH A SEPARATE SERVICE ACCOUNT.
# The existing N=1 run used --key-source bench, so both ranks held the same
# stand-in key material and `distinct_key_principals` came back false. That is why
# the paper says that run is not evidence about key release and points at P6
# instead. With 'kms' and each instance running as its OWN service account, each
# rank releases its own copy of the wrapped job key under its own IAM principal,
# and the two-domain commit and the two-domain key release become one result.
#
# What it still does NOT change: the release is authorized by IAM, not by an
# attestation. `key_release_attested` stays false and the word "attested" applied
# to key release stays wrong. See keyrelease.py and the D4 row of claim_evidence.
set -uo pipefail
RANK="${1:?node rank 0 or 1}"
MASTER="${2:?master internal IP}"
KEYSRC="${3:-kms}"
H=/home/hungdang
cd "$H"
. "$H/venv/bin/activate"
# The package lives at $H/SealPoint/sealpoint, and cwd is $H, so -m needs
# the path explicitly. On the GPU worker the chains ran from inside the
# repo and this was invisible.
export PYTHONPATH="$H/SealPoint${PYTHONPATH:+:$PYTHONPATH}"

# ONE WRAPPED CIPHERTEXT PER EPISODE, NOT ONE FOR ALL FIVE.
# KeyReleaseConfig.effective_aad binds the wrap to the JOB ID, so a ciphertext
# issued for one job cannot be replayed into another. That is the design working,
# and it is why a single kj.wrapped made all five episodes fail with
# "Decryption failed / INVALID_ARGUMENT" on 2026-08-08. The five ciphertexts were
# generated and wrapped INSIDE the confidential VM by wrap_kj.py, so K_J's
# plaintext never left the trust domain.
KEYFLAGS=()
if [ "$KEYSRC" = kms ]; then
  test -f "$H/kj.sha256" || { echo "FAIL: no $H/kj.sha256"; exit 1; }
  for j in 1 2 3 4 5; do
    test -f "$H/kj_s1b_rep${j}.wrapped" || { echo "FAIL: no $H/kj_s1b_rep${j}.wrapped"; exit 1; }
  done
  KEYFLAGS=(--key-source kms
            --kms-key "projects/PROJECT_ID/locations/us-central1/keyRings/sealpoint-p6/cryptoKeys/job-kek"
            --job-key-digest "$(cat "$H/kj.sha256")")
else
  KEYFLAGS=(--key-source bench)
fi

# THE EPOCH IS NOT 0 ANY MORE, AND THIS MODULE DOES NOT DERIVE IT.
# fsdp_overhead.py falls back to latest_epoch_hint() when --epoch is 0;
# distributed_commit.py passes --epoch straight into the Sealer. S1a's five
# re-admission episodes advanced the ledger, so a hardcoded 0 would be refused
# with "commit epoch N is behind the ledger max M", which is exactly how S1a
# failed the first time. Commits may share an epoch (only ADMISSIONS advance it),
# so every episode uses the current maximum.
read_epoch() {
  python - <<'PYEOF'
import json, sys
sys.path.insert(0, "/home/hungdang/SealPoint")
from sealpoint.ccf_anchor import CCFAnchor, CCFConfig
m = json.load(open("/home/hungdang/anchor.json"))["members"][0]
pem = open(m["service_identity_pem_file"]).read()
cfg = CCFConfig(address=m["address"], service_identity_pem=pem,
                client_cert=m.get("client_cert"), client_key=m.get("client_key"),
                service_identity_path=m["service_identity_pem_file"])
print(max(0, CCFAnchor(cfg).latest_epoch_hint()))
PYEOF
}
# THE EPOCH MOVES BETWEEN EPISODES, so it is read per episode and not once.
# Each episode ends in a recovery, and recovery appends an ADMISSION record,
# which advances the ledger by one. Reading the epoch once before the loop made
# episode 1 pass and episodes 2 to 5 fail with "commit epoch 8 is behind the
# ledger max 9" on 2026-08-08. Both ranks read it at the top of their episode,
# after the previous episode's process has exited, so the ledger is quiescent.

echo "=== S1b start rank=$RANK master=$MASTER keysrc=$KEYSRC ==="
mkdir -p "$H/s1b"
for i in 1 2 3 4 5; do
  OUT="$H/s1b/distributed_commit_s1b_rep${i}_gcp.json"
  if [ -f "$OUT" ]; then echo "-- ep $i present, skip"; continue; fi
  # --epoch 0 asks distributed_commit to derive the epoch from the ledger AND
  # AGREE it across ranks by taking the maximum of their reads. Having the
  # launcher read it per host was wrong: the two reads can straddle a peer's
  # admission, and the ranks then seal under different keys.
  echo "-- episode $i/5"
  # Per-episode wrap: see the KEYFLAGS comment above. Built as an array rather
  # than by interpolating a command substitution, because the latter word-splits
  # the path and fails silently on any directory containing a space.
  EP_KEYFLAGS=("${KEYFLAGS[@]}")
  if [ "$KEYSRC" = kms ]; then
    EP_KEYFLAGS+=(--wrapped-key "$H/kj_s1b_rep${i}.wrapped")
  fi
  torchrun --nnodes=2 --node_rank="$RANK" --nproc_per_node=1 \
    --master_addr="$MASTER" --master_port=$((29600 + i * 7)) \
    -m sealpoint.bench.distributed_commit \
    --backend gloo \
    --shards-per-rank 16 --shard-mib 16 \
    --job-id "sealpoint-dist-s1b-rep${i}" \
    --step 1000 --epoch 0 --incarnation 0 \
    --gcs-bucket sealpoint-rq1-PROJECT_ID-uc1 \
    --gcs-project PROJECT_ID \
    --gcs-prefix "dist-s1b-rep${i}/" \
    --anchor "$H/anchor.json" \
    "${EP_KEYFLAGS[@]}" \
    --out "$OUT" > "$H/s1b/ep${i}.log" 2>&1
  rc=$?
  echo "   rc=$rc"
  if [ "$RANK" = 0 ] && [ -f "$OUT" ]; then
    python - "$OUT" <<'PY'
import json, sys
g = json.load(open(sys.argv[1]))["gates"]
print("   world", g["world_size"],
      "| distinct hosts", g["distinct_hostnames"],
      "| distinct ids", g["distinct_instance_ids"],
      "| principals", g["distinct_key_principals"],
      "| anchor", g["anchor_realization"],
      "| recovered", f"{g['n_recovered_shards']}/{g['expected_total_shards']}")
PY
  fi
  sleep 20
done
echo "=== S1B_DONE rank=$RANK ==="
