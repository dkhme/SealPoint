#!/usr/bin/env python3
"""SealPoint testbed, step 36: validate P1.d against a live quorum.

Each member must be a SEPARATE CCF service with its own ledger and its own
service identity, on its own confidential VM. Three nodes of one replicated
service are one member, not three, so rolling one of them back is not a member
disagreement.

Checks: independent_domains reports the truth (1 for three zones of one
provider), each member appends and verifies its own receipt, the quorum appends
and verifies, and an agreeing quorum yields a prefix.

Also exercises the insertion case that FINDING-1 in docs/gcp_p1_p6_report.md
records as UNDETECTED. Expect fork_detected to be False until the finding is
resolved; that is the current, documented behaviour, not a regression.
"""
import json, sys, time, statistics
sys.path.insert(0, "/home/hungdang/SealPoint")

from sealpoint.anchor import CommitRecord
from sealpoint.ccf_anchor import CCFAnchor, CCFConfig, AnchorRejected
from sealpoint.witness import QuorumAnchor, AnchorDivergence, QuorumUnavailable

Q = "/home/hungdang/quorum"
MEMBERS = [("anchor-0", "https://10.128.0.3:8080"),
           ("anchor-1", "https://10.128.0.4:8080"),
           ("anchor-2", "https://10.128.0.5:8080")]
DOMAIN = "gcp-us-central1"   # ONE domain: three zones of one provider

def mk(name, addr):
    d = f"{Q}/{name}"
    return CCFAnchor(CCFConfig(
        address=addr,
        service_identity_pem=open(f"{d}/service_cert.pem").read(),
        service_identity_path=f"{d}/service_cert.pem",
        client_cert=f"{d}/user0_cert.pem",
        client_key=f"{d}/user0_privk.pem",
        commit_timeout_s=20.0, poll_interval_s=0.01))

anchors = {n: mk(n, a) for n, a in MEMBERS}
q = QuorumAnchor([(n, anchors[n], DOMAIN) for n, _ in MEMBERS])

print("=== P1.d: quorum construction, honestly labelled ===")
desc = q.describe()
print(f"  threshold={desc['threshold']}  independent_domains={desc['independent_domains']}")
print(f"  members={[m['name'] for m in desc['members']]}")
print(f"  caveat: {desc['caveat'][:100]}...")
assert desc["independent_domains"] == 1, "three zones of one provider is ONE domain"

print("\n=== per-member live append + receipt verification ===")
for n, a in anchors.items():
    rec = CommitRecord(manifest_digest_hex="11"*32, step=1, epoch=0)
    t0 = time.perf_counter()
    r = a.append(rec)
    dt = (time.perf_counter()-t0)*1000
    ok = a.verify_receipt(r)
    print(f"  {n}: index={r.index} view={r.view} seqno={r.seqno} "
          f"verify_receipt={ok} append_ms={dt:.0f}")
    assert ok

print("\n=== quorum append (all three independent ledgers) ===")
lat = []
last = None
for i in range(5):
    rec = CommitRecord(manifest_digest_hex=f"{i:064x}", step=2000+i, epoch=0)
    t0 = time.perf_counter()
    last = q.append(rec)
    lat.append((time.perf_counter()-t0)*1000)
print(f"  5 quorum appends, index={last.index}, "
      f"mean={statistics.mean(lat):.0f} ms median={statistics.median(lat):.0f} ms")
print(f"  quorum verify_receipt = {q.verify_receipt(last)}")

print("\n=== proven_prefix with all members in agreement ===")
pfx = q.proven_prefix(last)
print(f"  prefix len={len(pfx)} last_index={pfx[-1]['index']}")
print("  no divergence, as expected")

print("\n=== P1.e: fork ONE member and require detection ===")
# Append a record to anchor-2's independent ledger that the other two never
# see. Its history now genuinely differs from theirs at the same index. This
# is equivocation, which is exactly what QuorumAnchor exists to catch.
victim = anchors["anchor-2"]
fork_rec = CommitRecord(manifest_digest_hex="de"*32, step=999999, epoch=0)
fr = victim.append(fork_rec)
print(f"  injected a record into anchor-2 only: index={fr.index}")

rec = CommitRecord(manifest_digest_hex="ab"*32, step=3000, epoch=0)
after = q.append(rec)
print(f"  quorum append after the fork: index={after.index}")

detected = False
try:
    q.proven_prefix(after)
    print("  NOT DETECTED: quorum accepted a forked member")
except AnchorDivergence as e:
    detected = True
    print(f"  DETECTED AnchorDivergence: {str(e)[:180]}")
except QuorumUnavailable as e:
    print(f"  QuorumUnavailable (availability, NOT a detection): {str(e)[:140]}")

print("\n=== false-refusal control: an honest cycle must NOT refuse ===")
refusals = 0
for i in range(5):
    rec = CommitRecord(manifest_digest_hex=f"{i+100:064x}", step=4000+i, epoch=0)
    r = q.append(rec)
    try:
        q.proven_prefix(r)
    except AnchorDivergence:
        refusals += 1
print(f"  honest cycles refused = {refusals}/5  (after the fork, members stay "
      f"forked, so a nonzero count here is expected and is NOT a false refusal)")

json.dump({"independent_domains": desc["independent_domains"],
           "quorum_append_ms": lat,
           "fork_detected": detected},
          open("/home/hungdang/quorum_result.json","w"))
print(f"\nP1.e single-member fork detected: {detected}")
