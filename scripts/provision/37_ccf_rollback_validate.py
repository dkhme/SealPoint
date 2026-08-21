#!/usr/bin/env python3
"""SealPoint testbed, step 37: validate P1.e against a live quorum.

Reverts one member's ledger and requires AnchorDivergence. The script pauses
after its first phase and waits for a GO marker, so the operator can revert the
member externally, then re-tests the SAME composite receipt.

To revert a member to genesis, re-run 31_ccf_node.sh start and
32_ccf_governance.sh on that VM, which gives it a fresh empty ledger.

Confirmed result on 2026-07-30: AnchorDivergence raised, members splitting into
the honest pair and the reverted one reporting no commit at all.
"""
import os, sys, time, json
sys.path.insert(0, "/home/hungdang/SealPoint")
from sealpoint.anchor import CommitRecord
from sealpoint.ccf_anchor import CCFAnchor, CCFConfig
from sealpoint.witness import QuorumAnchor, AnchorDivergence, QuorumUnavailable

Q="/home/hungdang/quorum"; OUT="/home/hungdang/out"
M=[("anchor-0","https://10.128.0.3:8080"),("anchor-1","https://10.128.0.4:8080"),
   ("anchor-2","https://10.128.0.5:8080")]
def mk(n,a,pemdir=None):
    d=pemdir or f"{Q}/{n}"
    return CCFAnchor(CCFConfig(address=a,
        service_identity_pem=open(f"{d}/service_cert.pem").read(),
        service_identity_path=f"{d}/service_cert.pem",
        client_cert=f"{d}/user0_cert.pem", client_key=f"{d}/user0_privk.pem",
        commit_timeout_s=20.0, poll_interval_s=0.01))

anchors={n:mk(n,a) for n,a in M}
q=QuorumAnchor([(n,anchors[n],"gcp-us-central1") for n,_ in M])

rec=CommitRecord(manifest_digest_hex="c0"*32, step=50000, epoch=0)
r=q.append(rec)
print(f"[phase1] quorum append OK, composite index={r.index}", flush=True)
pfx=q.proven_prefix(r)
print(f"[phase1] proven_prefix OK, len={len(pfx)}, no divergence", flush=True)
for name,mr in q._composite[r.index]:
    print(f"[phase1]   {name} member_index={mr.index}", flush=True)

open(f"{OUT}/READY","w").write("ready")
print("[phase1] waiting for external wipe of anchor-2 (GO marker)...", flush=True)
for _ in range(600):
    if os.path.exists(f"{OUT}/GO"): break
    time.sleep(1)
print("[phase2] GO received, re-testing the SAME composite receipt", flush=True)
time.sleep(5)

result={"detected":None,"mode":None,"detail":None}
try:
    q.proven_prefix(r)
    result.update(detected=False, mode="accepted",
                  detail="quorum accepted a reverted member")
    print("[phase2] NOT DETECTED: quorum accepted the reverted member", flush=True)
except AnchorDivergence as e:
    result.update(detected=True, mode="AnchorDivergence", detail=str(e)[:400])
    print(f"[phase2] DETECTED AnchorDivergence: {str(e)[:300]}", flush=True)
except QuorumUnavailable as e:
    result.update(detected=False, mode="QuorumUnavailable", detail=str(e)[:400])
    print(f"[phase2] QuorumUnavailable (availability, NOT a detection): "
          f"{str(e)[:250]}", flush=True)

json.dump(result, open(f"{OUT}/rollback_result.json","w"), indent=2)
open(f"{OUT}/DONE","w").write("done")
print("[phase2] done", flush=True)
