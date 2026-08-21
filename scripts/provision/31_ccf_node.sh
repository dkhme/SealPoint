#!/usr/bin/env bash
# SealPoint testbed, step 31: run one CCF node on an anchor VM.
#
# Prerequisites on the VM: a container runtime, the image built from the CCF
# 7.0.10 Azure Linux RPM (see docs/gcp_p1_p6_report.md), the app bundle at
# ~/ccf_app, and for a joining node ~/service_cert.pem from the start node.
#
# GOTCHA, and it costs an hour if missed: a joining node fails with
# StartupSeqnoIsOld unless it starts from a recent snapshot, and
# snapshots.tx_count defaults to 10000 so no snapshot exists early in a run.
# This script sets tx_count to 10. If a join still fails, seed the joiner with
# the primary latest snapshot using 34_ccf_join_seeded.sh.
#
# A joined node then sits Pending until 33_ccf_trust_nodes.sh passes a
# transition_node_to_trusted proposal for it.
#
# CCF 7.x auto-detects SNP whenever /dev/sev-guest is writable, which it is on
# these VMs, so CCF_PLATFORM_OVERRIDE=Virtual is set EXPLICITLY below rather
# than left to a fallback. See the report for why virtual was chosen and what
# it costs.
#
# Usage: ROLE is start or join.
#   ccf_node.sh start <my_ip>
#   ccf_node.sh join  <my_ip> <target_ip>
# For join, service_cert.pem must already be staged at ~/service_cert.pem.
set -euo pipefail
ROLE="$1"; MY_IP="$2"; TARGET_IP="${3:-}"
IMG=sealpoint/ccf:7.0.10
WORK=$HOME/ccfwork
NODE=ccf-node

sudo docker rm -f "$NODE" >/dev/null 2>&1 || true
sudo rm -rf "$WORK"
mkdir -p "$WORK/ledger" "$WORK/snapshots"

if [ "$ROLE" = start ]; then
  cp -r "$HOME/ccf_app" "$WORK/app"
  sudo docker run --rm -v "$WORK":/work -w /work "$IMG" bash -lc '
    keygenerator.sh --name member0 --gen-enc-key >/dev/null 2>&1
    keygenerator.sh --name user0 >/dev/null 2>&1
    cp /opt/ccf/bin/validate.js /opt/ccf/bin/apply.js \
       /opt/ccf/bin/resolve.js /opt/ccf/bin/actions.js .'
  cat > "$WORK/config.json" <<EOF
{
  "network": {
    "node_to_node_interface": { "bind_address": "$MY_IP:8081" },
    "rpc_interfaces": { "primary": { "bind_address": "$MY_IP:8080" } }
  },
  "node_certificate": {
    "subject_name": "CN=CCF Node",
    "subject_alt_names": ["iPAddress:$MY_IP"],
    "curve_id": "Secp384R1",
    "initial_validity_days": 30
  },
  "command": {
    "type": "Start",
    "service_certificate_file": "service_cert.pem",
    "start": {
      "constitution_files": ["validate.js","apply.js","resolve.js","actions.js"],
      "members": [
        { "certificate_file": "member0_cert.pem",
          "encryption_public_key_file": "member0_enc_pubk.pem" }
      ],
      "service_configuration": { "recovery_threshold": 1 },
      "initial_service_certificate_validity_days": 30,
      "service_subject_name": "CN=SealPoint Freshness Anchor"
    }
  },
  "ledger": { "directory": "ledger" },
  "snapshots": { "directory": "snapshots", "tx_count": 10 },
  "logging": { "format": "Text" },
  "ledger_signatures": { "tx_count": 5000, "delay": "300ms" }
}
EOF
else
  cp "$HOME/service_cert.pem" "$WORK/service_cert.pem"
  cat > "$WORK/config.json" <<EOF
{
  "network": {
    "node_to_node_interface": { "bind_address": "$MY_IP:8081" },
    "rpc_interfaces": { "primary": { "bind_address": "$MY_IP:8080" } }
  },
  "node_certificate": {
    "subject_name": "CN=CCF Node",
    "subject_alt_names": ["iPAddress:$MY_IP"],
    "curve_id": "Secp384R1",
    "initial_validity_days": 30
  },
  "command": {
    "type": "Join",
    "service_certificate_file": "service_cert.pem",
    "join": { "retry_timeout": "1s", "target_rpc_address": "$TARGET_IP:8080" }
  },
  "ledger": { "directory": "ledger" },
  "snapshots": { "directory": "snapshots", "tx_count": 10 },
  "logging": { "format": "Text" },
  "ledger_signatures": { "tx_count": 5000, "delay": "300ms" }
}
EOF
fi

sudo docker run --rm -v "$WORK":/work -w /work "$IMG" \
  js_generic --config /work/config.json --check >/dev/null

sudo docker run -d --name "$NODE" --network host -v "$WORK":/work -w /work \
  -e CCF_PLATFORM_OVERRIDE=Virtual "$IMG" \
  js_generic --config /work/config.json --log-level info >/dev/null

for i in $(seq 1 90); do
  if sudo test -s "$WORK/service_cert.pem"; then break; fi
  sleep 1
done
if ! sudo test -s "$WORK/service_cert.pem"; then
  echo "$(hostname -s) $ROLE: NO SERVICE CERT"
  sudo docker logs --tail 40 "$NODE" 2>&1 | tail -40
  exit 1
fi
echo "$(hostname -s) $ROLE: node up on $MY_IP"
sudo docker logs "$NODE" 2>&1 | grep -i -m2 -E "Network is now open|Joined|Starting|platform" || true
