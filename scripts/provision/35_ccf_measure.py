#!/usr/bin/env python3
"""SealPoint testbed, step 35: measure the live CCF anchor.

Reports append-to-committed, receipt availability, and receipt verification,
and proves cross-host replication by reading the prefix from each follower and
by writing through a follower.

IMPORTANT, this is the corrected version. An earlier variant honoured the
Retry-After header CCF sends with the historical-query 202. CCF advertises 3
seconds, so that variant measured its own poll granularity and reported
receipt availability as 3090 ms instead of the real 98.7 ms, a factor of 31.
This version polls every 10 ms and records what CCF advertised, so the
artifact cannot come back silently.

Run inside the CCF container on the primary, with the work directory mounted.
"""
import hashlib, json, statistics, subprocess, sys, time
import ccf.receipt
from cryptography.x509 import load_pem_x509_certificate

PRIMARY="10.128.0.3:8080"; FOLLOWERS=["10.128.0.4:8080","10.128.0.5:8080"]
SC="service_cert.pem"; CERT="user0_cert.pem"; KEY="user0_privk.pem"

def curl(addr, path, method="GET", body=None):
    cmd=["curl","-s","-i","--cacert",SC,"--cert",CERT,"--key",KEY,"-X",method,
         f"https://{addr}{path}"]
    if body is not None:
        cmd+=["-H","content-type: application/json","--data-binary",body]
    out=subprocess.run(cmd,capture_output=True).stdout.decode(errors="replace")
    head,_,payload=out.partition("\r\n\r\n")
    lines=head.split("\r\n")
    if not lines or len(lines[0].split())<2: return 0,{},out
    status=int(lines[0].split()[1]); hdr={}
    for ln in lines[1:]:
        if ":" in ln:
            k,v=ln.split(":",1); hdr[k.strip().lower()]=v.strip()
    return status,hdr,payload

def canonical(obj):
    return json.dumps({k:obj[k] for k in sorted(obj)},separators=(",",":"),
                      ensure_ascii=False).encode()

def verify(receipt, svc_pem):
    lc=receipt["leaf_components"]
    leaf=hashlib.sha256(
        bytes.fromhex(lc["write_set_digest"])
        + hashlib.sha256(lc["commit_evidence"].encode()).digest()
        + (bytes.fromhex(lc["claims_digest"]) if "claims_digest" in lc else b"")
    ).digest().hex()
    root=ccf.receipt.root(leaf,receipt["proof"])
    nc=load_pem_x509_certificate(receipt["cert"].encode())
    ccf.receipt.verify(root,receipt["signature"],nc)
    sc=load_pem_x509_certificate(svc_pem.encode())
    ends=[load_pem_x509_certificate(e.encode())
          for e in receipt.get("service_endorsements",[]) or []]
    ccf.receipt.check_endorsements(nc,sc,ends)
    return root

RA=[None]
svc_pem=open(SC).read()
N=int(sys.argv[1]) if len(sys.argv)>1 else 30

print(f"=== node list / consensus check ===")
for a in [PRIMARY]+FOLLOWERS:
    s,_,p=curl(a,"/node/state")
    try: st=json.loads(p)
    except Exception: st={}
    print(f"  {a}  http={s}  state={st.get('state')}  seqno={st.get('last_signed_seqno')}")

print(f"\n=== {N} appends against the primary (3-node consensus) ===")
commit_ms=[]; fetch_ms=[]; verify_ms=[]; last=None
for i in range(N):
    rec={"type":"commit","manifest_digest":f"{i:064x}","step":10000+i,"epoch":0}
    t0=time.perf_counter()
    s,h,p=curl(PRIMARY,"/app/sealpoint/records","POST",json.dumps(rec))
    if s!=200: print(f"  append {i} HTTP {s}: {p[:120]}"); continue
    tx=h["x-ms-ccf-transaction-id"]
    while True:
        _,_,q=curl(PRIMARY,f"/app/tx?transaction_id={tx}")
        stt=json.loads(q).get("status")
        if stt=="Committed": break
        if stt=="Invalid": print(f"  {i} INVALID"); break
        time.sleep(0.005)
    commit_ms.append((time.perf_counter()-t0)*1000)
    t1=time.perf_counter(); r=None
    for _ in range(400):
        s,h,p=curl(PRIMARY,f"/app/receipt?transaction_id={tx}")
        if s==200: r=json.loads(p); break
        if s==202:
            if RA[0] is None: RA[0]=h.get("retry-after")
            time.sleep(0.01); continue
        break
    if r is None: continue
    fetch_ms.append((time.perf_counter()-t1)*1000)
    t2=time.perf_counter(); verify(r,svc_pem); verify_ms.append((time.perf_counter()-t2)*1000)
    last=(tx,json.loads(p) if False else r,rec)

def stat(name,xs):
    if not xs: print(f"  {name}: no samples"); return
    xs2=sorted(xs)
    print(f"  {name}: n={len(xs)} mean={statistics.mean(xs):.1f} "
          f"median={statistics.median(xs):.1f} p95={xs2[int(len(xs2)*0.95)-1]:.1f} "
          f"min={xs2[0]:.1f} max={xs2[-1]:.1f}  (ms)")

print("\n=== LATENCY, live 3-node CCF on SEV-SNP CVMs, 3 zones ===")
stat("append_to_committed", commit_ms)
stat("receipt_fetch      ", fetch_ms)
stat("receipt_verify     ", verify_ms)

print("\n=== cross-host replication: read the prefix from each FOLLOWER ===")
for a in FOLLOWERS:
    s,_,p=curl(a,"/app/sealpoint/records?from=0&to=5")
    try: n=len(json.loads(p))
    except Exception: n=-1
    print(f"  {a}  http={s}  records_visible={n}")

print("\n=== write via a FOLLOWER (forwarding/redirect to primary) ===")
rec={"type":"commit","manifest_digest":"ff"*32,"step":99999,"epoch":0}
s,h,p=curl(FOLLOWERS[0],"/app/sealpoint/records","POST",json.dumps(rec))
print(f"  http={s} body={p.strip()[:100]} tx={h.get('x-ms-ccf-transaction-id')}")

json.dump({"append_to_committed_ms":commit_ms,"receipt_fetch_ms":fetch_ms,
           "receipt_verify_ms":verify_ms},open("/work/latency.json","w"))
print(f"\nCCF advertised Retry-After = {RA[0]!r}")
print("MEASUREMENT DONE")
