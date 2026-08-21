#!/usr/bin/env bash
# S1a: five independent elastic re-admission episodes against the live anchor.
#
# Root is required, and only for one stage: the TDX quote is read through a
# root-owned mkdir under a root-owned configfs. The GPU half does not need it.
#
# Two environment facts this wrapper exists to get right:
#
#   PY must be the BENCH virtual environment, because the drill talks to the live
#   CCF service and receipt verification needs the `ccf` package.
#
#   SEALPOINT_VERIFIER_PYTHON must be the GPU virtual environment, because the
#   verifier's dependency set downgrades cryptography below what ccf requires and
#   so cannot live in the same environment. Without this the drill would record
#   the GPU stage as unavailable and write a null for its duration, which is the
#   exact defect this plan item exists to remove.
#
# sudo resets HOME, so every path is passed explicitly rather than expanded
# inside the elevated shell.
#
# SEALPOINT_SRC is the one that bites. 61_readmission_live.py does
#     sys.path.insert(0, os.environ.get("SEALPOINT_SRC", os.path.expanduser("~")))
# and under sudo that default expands to /root, where the sealpoint package is
# not. The import of sealpoint.attestation would then fail, both attestation
# stages would report themselves unavailable, and the drill would write nulls for
# exactly the two timings this plan item exists to fill, while exiting zero.
set -uo pipefail
H=/home/hungdang

sudo env \
  SEALPOINT_BUCKET=sealpoint-rq1-PROJECT_ID-uc1 \
  SEALPOINT_PROJECT=PROJECT_ID \
  SEALPOINT_SRC="$H/SealPoint" \
  SEALPOINT_VERIFIER_PYTHON="$H/venvgpu/bin/python3" \
  PY="$H/venv/bin/python" \
  ANCHOR="$H/anchor.json" \
  OUTDIR="$H/s1" \
  REPS=5 \
  bash "$H/SealPoint/scripts/provision/65_readmission_n5.sh"
RC=$?
echo "S1A_RC=$RC"

# The drill ran as root, so its outputs are root-owned. Hand them back before
# anything tries to collect them.
sudo chown -R "$(id -u):$(id -g)" "$H/s1" 2>/dev/null || true

echo "=== per-episode gates and the two timings that were null before ==="
"$H/venv/bin/python" - <<'PY'
import glob, json, statistics
files = sorted(glob.glob("/home/hungdang/s1/readmission_live_rep*_gcp.json"))
print(f"episodes: {len(files)}")
tdx, gpu, cat, res, wall = [], [], [], [], []
for f in files:
    d = json.load(open(f)); r = d["drill"]
    print(f"  {f.split('/')[-1]}: epoch {r['old_epoch']}->{r['new_epoch']} "
          f"inc {r['new_incarnation']} shards {r['recovered_shards']}/{r['expected_shards']} "
          f"tdx {r.get('attestation_ms')} gpu {r.get('gpu_attestation_ms')}")
    if r.get("attestation_ms") is not None: tdx.append(r["attestation_ms"])
    if r.get("gpu_attestation_ms") is not None: gpu.append(r["gpu_attestation_ms"])
    cat.append(r["manifest_catchup_ms"]); res.append(r["resume_commit_ms"])
    wall.append(d["wall_ms"])
def rep(name, xs):
    if not xs:
        print(f"  {name:22s} NONE RECORDED"); return
    print(f"  {name:22s} n={len(xs)} mean={statistics.fmean(xs):9.1f} ms  "
          f"range {min(xs):9.1f} to {max(xs):9.1f}")
print("\naggregate (mean with observed range, no confidence interval):")
for n, xs in (("tdx quote", tdx), ("gpu attestation", gpu),
              ("manifest catchup", cat), ("resume commit", res), ("wall", wall)):
    rep(n, xs)
PY
echo "=== S1A_DONE ==="
