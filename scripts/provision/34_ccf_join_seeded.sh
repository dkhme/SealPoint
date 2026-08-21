#!/usr/bin/env bash
# Join with a pre-seeded snapshot so startup_seqno is recent.
set -euo pipefail
MY_IP="$1"; TARGET_IP="$2"; SNAP="$3"
IMG=sealpoint/ccf:7.0.10; WORK=$HOME/ccfwork; NODE=ccf-node
sudo docker rm -f "$NODE" >/dev/null 2>&1 || true
sudo rm -rf "$WORK"; mkdir -p "$WORK/ledger" "$WORK/snapshots"
cp "$HOME/service_cert.pem" "$WORK/service_cert.pem"
cp "$HOME/latest_snapshot" "$WORK/snapshots/$SNAP"
echo "  seeded snapshot: $(ls -la $WORK/snapshots/)"
cat > "$WORK/config.json" <<CFG
{
  "network": {
    "node_to_node_interface": { "bind_address": "$MY_IP:8081" },
    "rpc_interfaces": { "primary": { "bind_address": "$MY_IP:8080" } }
  },
  "node_certificate": {
    "subject_name": "CN=CCF Node",
    "subject_alt_names": ["iPAddress:$MY_IP"],
    "curve_id": "Secp384R1", "initial_validity_days": 30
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
CFG
sudo docker run -d --name "$NODE" --network host -v "$WORK":/work -w /work \
  -e CCF_PLATFORM_OVERRIDE=Virtual "$IMG" js_generic --config /work/config.json --log-level info >/dev/null
sleep 15
echo "=== join outcome ==="
sudo docker logs "$NODE" 2>&1 | grep -i -E "join|snapshot|Trusted|error" | tail -6
