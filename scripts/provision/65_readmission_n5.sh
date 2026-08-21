#!/usr/bin/env bash
# S1: the elastic re-admission drill, five independent episodes.
#
# Plan: ../../7-aug.md item S1. Run ON an instance, with privilege, because the
# configfs-tsm report entry the TDX measurement needs is a root-owned mkdir under
# a root-owned configfs. The GPU half does NOT need root.
#
# WHY FIVE SEPARATE INVOCATIONS AND NOT A --reps FLAG.
# Each drill must be an independent episode with its own job identity. Section 8
# explains why: recovery selects the newest commit record in the receipt-proven
# prefix WITHOUT filtering by job identity, so against a ledger shared between
# jobs a recovery can select another job's record and refuse for an entirely
# benign reason, with a message indistinguishable from the operator-deletion
# attack it exists to catch. The live adversarial re-run handles this the same
# way, one sequential episode per job. A --reps loop inside one job id would
# reuse the namespace and make every rep after the first ambiguous.
#
# The paper reports the mean with the observed range and declines confidence
# intervals at these sample counts. The aggregator follows that, deliberately.
set -uo pipefail
cd "$(dirname "$0")"

: "${SEALPOINT_BUCKET:?set SEALPOINT_BUCKET (no gs:// prefix)}"
: "${SEALPOINT_PROJECT:?set SEALPOINT_PROJECT}"
ANCHOR="${ANCHOR:-$HOME/anchor.json}"
PY="${PY:-$HOME/venv/bin/python}"
OUTDIR="${OUTDIR:-$HOME/s1}"
REPS="${REPS:-5}"

mkdir -p "$OUTDIR"

if [ ! -f "$ANCHOR" ]; then
  echo "FAIL: no anchor config at $ANCHOR." >&2
  echo "The live CCF anchor must be deployed first (scripts 30b, 31 to 38)." >&2
  echo "Running against the LocalFileAnchor test double would measure the" >&2
  echo "double and not the service, which is the whole point of this drill." >&2
  exit 1
fi

echo "== S1: $REPS independent re-admission episodes =="
echo "   anchor: $ANCHOR"
echo "   bucket: gs://$SEALPOINT_BUCKET"
echo "   euid:   $(id -u)  (0 needed for the TDX half)"

fail=0
for i in $(seq 1 "$REPS"); do
  # A distinct job id per episode. Also a distinct GCS prefix, so one episode's
  # objects can never be selected by another episode's recovery.
  JOB="sealpoint-readmit-live-rep${i}"
  OUT="$OUTDIR/readmission_live_rep${i}_gcp.json"
  echo
  echo "-- episode $i/$REPS: job $JOB"
  "$PY" 61_readmission_live.py \
      --anchor "$ANCHOR" \
      --gcs-bucket "$SEALPOINT_BUCKET" \
      --gcs-project "$SEALPOINT_PROJECT" \
      --gcs-prefix "readmit-s1-rep${i}/" \
      --job-id "$JOB" \
      --out "$OUT" >"$OUTDIR/rep${i}.log" 2>&1
  rc=$?
  if [ $rc -ne 0 ]; then
    echo "   FAILED rc=$rc, see $OUTDIR/rep${i}.log" >&2
    fail=1
    continue
  fi
  # Report the gates that decide whether this episode is usable at all.
  "$PY" - "$OUT" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1]))
r = d["drill"]
g = d.get("gpu_attestation", {})
print(f"   epoch {r['old_epoch']}->{r['new_epoch']} "
      f"incarnation {r['new_incarnation']} "
      f"shards {r['recovered_shards']}/{r['expected_shards']} "
      f"isolated={r['new_incarnation_key_isolated']} "
      f"recommitted={r['resumed_committed']}")
print(f"   tdx {r.get('attestation_ms')} ms  gpu {r.get('gpu_attestation_ms')} ms  "
      f"catchup {r['manifest_catchup_ms']:.1f} ms  "
      f"resume {r['resume_commit_ms']:.1f} ms  wall {d['wall_ms']:.1f} ms")
ok = (r["membership_changed"] and r["epoch_advanced"]
      and r["recovered_shards"] == r["expected_shards"]
      and r["new_incarnation_key_isolated"] and r["resumed_committed"])
print(f"   episode usable: {ok}")
sys.exit(0 if ok else 3)
PYEOF
  [ $? -ne 0 ] && { echo "   gates NOT met; episode excluded" >&2; fail=1; }
done

echo
echo "== aggregate =="
"$PY" 66_readmission_aggregate.py \
    --inputs "$OUTDIR"/readmission_live_rep*_gcp.json \
    --out "$OUTDIR/readmission_live_n5_summary_gcp.json" || fail=1

echo
if [ $fail -ne 0 ]; then
  echo "S1 completed WITH FAILURES. Do not report a mean until they are" >&2
  echo "explained; a partial set is a result about the harness, not the design." >&2
  exit 1
fi
echo "S1 done. Copy $OUTDIR/*.json back into results_raw/ under the SealPoint"
echo "repo only. These are SealPoint results and must not land in GraphSeal."
