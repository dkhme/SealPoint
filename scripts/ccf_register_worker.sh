#!/usr/bin/env bash
# One-off: register the worker's EXISTING public user certificate with the new
# CCF service, so the worker keeps its own private key. Mirrors step 2 of
# 32_ccf_governance.sh. Runs inside the container.
set -euo pipefail
cd /work
ADDR="${CCF_ADDR:-127.0.0.1:8080}"
SC=service_cert.pem
API="api-version=2024-07-01"
MID=$(cat member0_id)
python3 - <<'PY'
import json
json.dump({"actions":[{"name":"set_user","args":{"cert":open("w0_cert.pem").read()}}]},
          open("p_w0.json","w"))
PY
resp=$(ccf_cose_sign1 --ccf-gov-msg-type proposal \
  --ccf-gov-msg-created_at "$(date -uIs)" \
  --signing-key member0_privk.pem --signing-cert member0_cert.pem \
  --content p_w0.json \
  | curl -s "https://$ADDR/gov/members/proposals:create?$API" \
      --cacert "$SC" --data-binary @- -H "content-type: application/cose")
pid=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalId',''))")
state=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalState',''))")
echo "proposal state=$state id=${pid:0:16}"
if [ "$state" = "Open" ]; then
  printf '%s' '{"ballot": "export function vote (proposal, proposerId) { return true }"}' > ballot_w0.json
  resp=$(ccf_cose_sign1 --ccf-gov-msg-type ballot \
    --ccf-gov-msg-created_at "$(date -uIs)" --ccf-gov-msg-proposal_id "$pid" \
    --signing-key member0_privk.pem --signing-cert member0_cert.pem \
    --content ballot_w0.json \
    | curl -s "https://$ADDR/gov/members/proposals/$pid/ballots/$MID:submit?$API" \
        --cacert "$SC" --data-binary @- -H "content-type: application/cose")
  state=$(printf '%s' "$resp" | python3 -c "import json,sys; print(json.load(sys.stdin).get('proposalState',''))")
  echo "after ballot: state=$state"
fi
echo "REGISTER_W0_DONE state=$state"
