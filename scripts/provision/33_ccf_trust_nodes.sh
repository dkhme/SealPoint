#!/usr/bin/env bash
# Trust every Pending node. Runs inside the CCF container on the primary.
set -euo pipefail
cd /work
ADDR="${CCF_ADDR:-10.128.0.3:8080}"
SC=service_cert.pem
API="api-version=2024-07-01"
MID=$(cat member0_id)
VF=$(date -u +%Y%m%d%H%M%SZ)

curl -s --cacert "$SC" "https://$ADDR/gov/service/nodes?$API" > /tmp/nodes.json
PENDING=$(jq -r '.value[] | select(.status=="Pending") | .nodeId' /tmp/nodes.json)
if [ -z "$PENDING" ]; then echo "  no Pending nodes"; jq -r '.value[] | "  \(.nodeId[0:12]) \(.status)"' /tmp/nodes.json; exit 0; fi

for NID in $PENDING; do
  echo "--- trusting ${NID:0:12} ---"
  jq -n --arg nid "$NID" --arg vf "$VF" \
    '{actions:[{name:"transition_node_to_trusted",args:{node_id:$nid,valid_from:$vf}}]}' > p_trust.json
  RESP=$(ccf_cose_sign1 --ccf-gov-msg-type proposal --ccf-gov-msg-created_at "$(date -uIs)" \
    --signing-key member0_privk.pem --signing-cert member0_cert.pem --content p_trust.json \
    | curl -s "https://$ADDR/gov/members/proposals:create?$API" --cacert "$SC" \
        --data-binary @- -H "content-type: application/cose")
  PID=$(printf '%s' "$RESP" | jq -r '.proposalId // empty')
  ST=$(printf '%s' "$RESP" | jq -r '.proposalState // empty')
  echo "  state=$ST"
  if [ "$ST" = "Open" ] && [ -n "$PID" ]; then
    printf '%s' '{"ballot": "export function vote (proposal, proposerId) { return true }"}' > ballot.json
    RESP=$(ccf_cose_sign1 --ccf-gov-msg-type ballot --ccf-gov-msg-created_at "$(date -uIs)" \
      --ccf-gov-msg-proposal_id "$PID" --signing-key member0_privk.pem \
      --signing-cert member0_cert.pem --content ballot.json \
      | curl -s "https://$ADDR/gov/members/proposals/$PID/ballots/$MID:submit?$API" \
          --cacert "$SC" --data-binary @- -H "content-type: application/cose")
    echo "  after ballot: $(printf '%s' "$RESP" | jq -r '.proposalState // .')"
  fi
  [ "$ST" = "Accepted" ] || [ -n "$PID" ] || echo "  RAW: $RESP"
done
sleep 5
echo "=== node list now ==="
curl -s --cacert "$SC" "https://$ADDR/gov/service/nodes?$API" | jq -r '.value[] | "  \(.nodeId[0:12]) \(.status)"'
