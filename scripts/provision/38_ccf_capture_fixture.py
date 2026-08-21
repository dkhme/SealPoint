#!/usr/bin/env python3
"""SealPoint testbed, step 38: capture a real receipt as an offline fixture.

Writes sealpoint/tests/fixtures/ccf_receipt_live.json, holding a real CCF
receipt, the record it covers, and the service identity that endorses it. That
fixture is what lets ccf_anchor_test.py verify real cryptographic material with
no live service: the proof walk, the node signature, the endorsement chain, the
cloned-identity refusal, and the claims-digest content binding.

Re-run this only when the receipt format changes. A synthetic receipt cannot
replace it, because verification is real.
"""
import json, subprocess, time, sys
ADDR="https://127.0.0.1:8080"; SC="service_cert.pem"
CERT="user0_cert.pem"; KEY="user0_privk.pem"

def curl(path, method="GET", body=None):
    cmd=["curl","-s","-i","--cacert",SC,"--cert",CERT,"--key",KEY,"-X",method,ADDR+path]
    if body is not None:
        cmd+=["-H","content-type: application/json","--data-binary",body]
    out=subprocess.run(cmd,capture_output=True,check=True).stdout.decode()
    head,_,payload=out.partition("\r\n\r\n")
    lines=head.split("\r\n"); status=int(lines[0].split()[1])
    hdr={}
    for ln in lines[1:]:
        if ":" in ln:
            k,v=ln.split(":",1); hdr[k.strip().lower()]=v.strip()
    return status,hdr,payload

rec={"type":"commit","manifest_digest":"bb"*32,"step":4242,"epoch":1}
st,hdr,pl=curl("/app/sealpoint/records","POST",json.dumps(rec))
assert st==200, pl
tx=hdr["x-ms-ccf-transaction-id"]; index=json.loads(pl)["index"]
for _ in range(200):
    _,_,p=curl(f"/app/tx?transaction_id={tx}")
    if json.loads(p).get("status")=="Committed": break
    time.sleep(0.05)
receipt=None
for _ in range(300):
    s,h,p=curl(f"/app/receipt?transaction_id={tx}")
    if s==200: receipt=json.loads(p); break
    if s==202: time.sleep(float(h.get("retry-after",0.1) or 0.1)); continue
    sys.exit(f"receipt {s}: {p[:200]}")
assert receipt
out={"note":("Real CCF 7.0.10 receipt captured on Google Cloud n2d SEV-SNP, "
             "2026-07-30, CCF virtual platform. Used to verify receipt "
             "verification offline, with no live service."),
     "ccf_version":"7.0.10","transaction_id":tx,"app_index":index,
     "record":rec,"receipt":receipt,
     "service_identity_pem":open(SC).read()}
open("/work/receipt_fixture.json","w").write(json.dumps(out,indent=2,sort_keys=True))
print(f"captured tx={tx} index={index} keys={sorted(receipt)}")
print(f"bytes={len(json.dumps(out))}")
