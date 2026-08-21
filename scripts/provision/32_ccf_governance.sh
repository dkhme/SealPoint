#!/usr/bin/env bash
# Governance bootstrap: activate the member, open the service, register the
# user, deploy the SealPoint app. Runs INSIDE the CCF container so it has the
# tooling and can read the root-owned files the node wrote.
set -euo pipefail
cd /work
ADDR="${CCF_ADDR:-127.0.0.1:8080}"
SC=service_cert.pem
API="api-version=2024-07-01"

echo "=== member id (sha256 of the DER cert) ==="
python3 - <<'PY'
import hashlib, subprocess
der = subprocess.run(["openssl","x509","-in","member0_cert.pem","-outform","DER"],
                     capture_output=True, check=True).stdout
open("member0_id","w").write(hashlib.sha256(der).hexdigest())
PY
MID=$(cat member0_id)
echo "  $MID"

echo "=== activate member: update state digest ==="
: > empty_file
ccf_cose_sign1 \
  --ccf-gov-msg-type state_digest \
  --ccf-gov-msg-created_at "$(date -uIs)" \
  --signing-key member0_privk.pem \
  --signing-cert member0_cert.pem \
  --content empty_file \
  | curl -s "https://$ADDR/gov/members/state-digests/$MID:update?$API" \
      -X POST --cacert "$SC" \
      --key member0_privk.pem --cert member0_cert.pem \
      --data-binary @- -H "content-type: application/cose" > request.json
cat request.json; echo

echo "=== activate member: ack the digest ==="
ccf_cose_sign1 \
  --ccf-gov-msg-type ack \
  --ccf-gov-msg-created_at "$(date -uIs)" \
  --signing-key member0_privk.pem \
  --signing-cert member0_cert.pem \
  --content request.json \
  | curl -s "https://$ADDR/gov/members/state-digests/$MID:ack?$API" \
      --cacert "$SC" --data-binary @- -H "content-type: application/cose"
echo

echo "=== member status ==="
curl -s --cacert "$SC" "https://$ADDR/gov/service/members/$MID?$API" \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print('  status:', d.get('status'))" 2>&1

submit() {
  local name="$1" file="$2"
  echo "--- proposal: $name ---"
  local resp pid state
  resp=$(ccf_cose_sign1 \
    --ccf-gov-msg-type proposal \
    --ccf-gov-msg-created_at "$(date -uIs)" \
    --signing-key member0_privk.pem \
    --signing-cert member0_cert.pem \
    --content "$file" \
    | curl -s "https://$ADDR/gov/members/proposals:create?$API" \
        --cacert "$SC" --data-binary @- -H "content-type: application/cose")
  pid=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalId',''))" 2>/dev/null || true)
  state=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalState',''))" 2>/dev/null || true)
  echo "  state=$state id=${pid:0:16}"
  if [ -z "$state" ]; then echo "  RAW: $resp"; return 1; fi
  if [ "$state" = "Open" ] && [ -n "$pid" ]; then
    printf '%s' '{"ballot": "export function vote (proposal, proposerId) { return true }"}' > ballot.json
    resp=$(ccf_cose_sign1 \
      --ccf-gov-msg-type ballot \
      --ccf-gov-msg-created_at "$(date -uIs)" \
      --ccf-gov-msg-proposal_id "$pid" \
      --signing-key member0_privk.pem \
      --signing-cert member0_cert.pem \
      --content ballot.json \
      | curl -s "https://$ADDR/gov/members/proposals/$pid/ballots/$MID:submit?$API" \
          --cacert "$SC" --data-binary @- -H "content-type: application/cose")
    state=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalState',''))" 2>/dev/null || true)
    echo "  after ballot: state=$state"
    [ "$state" = "Accepted" ] || { echo "  RAW: $resp"; return 1; }
  fi
}

echo "=== 1. transition_service_to_open ==="
python3 - <<'PY'
import json
json.dump({"actions":[{"name":"transition_service_to_open",
                       "args":{"next_service_identity":open("service_cert.pem").read()}}]},
          open("p_open.json","w"))
PY
submit transition_service_to_open p_open.json

echo "=== 2. set_user (user0) ==="
python3 - <<'PY'
import json
json.dump({"actions":[{"name":"set_user","args":{"cert":open("user0_cert.pem").read()}}]},
          open("p_user.json","w"))
PY
submit set_user p_user.json

echo "=== 3. set_js_app (SealPoint bundle) ==="
python3 - <<'PY'
import json
metadata = json.load(open("app/app.json"))
module = open("app/src/sealpoint.js").read()
json.dump({"actions":[{"name":"set_js_app","args":{
    "bundle":{"metadata":metadata,
              "modules":[{"name":"sealpoint.js","module":module}]}}}]},
          open("p_app.json","w"))
PY
submit set_js_app p_app.json

echo "=== service open? ==="
curl -s --cacert "$SC" "https://$ADDR/node/network" \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print('  service_status:', d.get('service_status'), '| view:', d.get('current_view'))" 2>&1
