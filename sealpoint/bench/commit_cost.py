"""RQ1 commit-cost decomposition benchmark.

Measures the phase-two terms the paper's Section 8 derivation predicts:
seal, digest, and the manifest/anchor append, plus the GCM-vs-GCM-SIV
ablation ("the measured price of misuse resistance"). It deliberately
does NOT measure the phase-one GPU-to-CVM snapshot or the Cloud Storage
upload: those need the real a3-highgpu-1g instance and a real bucket,
and inventing them here would be exactly the projection-laundering the
playbook forbids. This harness produces the CPU-side terms honestly and
leaves the platform terms to the cloud runs.

Run:
    python -m sealpoint.bench.commit_cost --mb 256 --shards 8 --reps 5

Output: a readable table plus results_raw/commit_cost.json, with enough
provenance (host, CPU count, python/lib versions, timestamp, git commit)
that a number in the paper can be traced back to the run that produced
it.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass

from .. import __version__
from ..anchor import LocalFileAnchor
from ..crypto import Sealer
from ..manifest import Manifest, ShardEntry, merkle_root, shard_digest


@dataclass
class Timing:
    label: str
    reps: int
    mean_ms: float
    stdev_ms: float
    min_ms: float
    max_ms: float
    throughput_mib_s: float | None = None


def _stats(label: str, samples_ms: list[float],
           total_bytes: int | None = None) -> Timing:
    mean = statistics.fmean(samples_ms)
    tput = None
    if total_bytes is not None and mean > 0:
        tput = (total_bytes / (1024 * 1024)) / (mean / 1000.0)
    return Timing(
        label=label, reps=len(samples_ms), mean_ms=mean,
        stdev_ms=statistics.stdev(samples_ms) if len(samples_ms) > 1 else 0.0,
        min_ms=min(samples_ms), max_ms=max(samples_ms),
        throughput_mib_s=tput,
    )


def _git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def bench(total_mib: int, shard_count: int, reps: int,
          tmpdir: str) -> dict:
    job_key = bytes(range(32))
    job_id = "bench"
    per_shard = (total_mib * 1024 * 1024) // shard_count
    payload = os.urandom(per_shard)
    shards = [payload for _ in range(shard_count)]  # same bytes, distinct
    total_bytes = per_shard * shard_count

    results: list[Timing] = []

    # --- sealing: GCM-SIV (the deployment mode) ---
    siv = Sealer(job_key, job_id, epoch=0, incarnation=0)
    samples = []
    sealed_ref: list[bytes] = []
    for r in range(reps):
        t0 = time.perf_counter()
        out = [siv.seal(1000 + r, i, s) for i, s in enumerate(shards)]
        samples.append((time.perf_counter() - t0) * 1000)
        if r == 0:
            sealed_ref = out
    results.append(_stats("seal AES-256-GCM-SIV", samples, total_bytes))

    # --- sealing: bare GCM (ablation only; never a deployment path) ---
    gcm = Sealer(job_key, job_id, epoch=0, incarnation=0,
                 ablation_bare_gcm=True)
    samples = []
    for r in range(reps):
        t0 = time.perf_counter()
        [gcm.seal(2000 + r, i, s) for i, s in enumerate(shards)]
        samples.append((time.perf_counter() - t0) * 1000)
    results.append(_stats("seal AES-256-GCM (ablation)", samples,
                          total_bytes))

    # --- unsealing (recovery-path cost) ---
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        [siv.unseal(1000, i, c) for i, c in enumerate(sealed_ref)]
        samples.append((time.perf_counter() - t0) * 1000)
    results.append(_stats("unseal AES-256-GCM-SIV", samples, total_bytes))

    # --- per-shard digests ---
    samples = []
    digests: list[bytes] = []
    for r in range(reps):
        t0 = time.perf_counter()
        d = [shard_digest(c) for c in sealed_ref]
        samples.append((time.perf_counter() - t0) * 1000)
        if r == 0:
            digests = d
    results.append(_stats("shard digests (SHA-256)", samples, total_bytes))

    # --- Merkle root (should be negligible vs the content digests) ---
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        merkle_root(digests)
        samples.append((time.perf_counter() - t0) * 1000)
    results.append(_stats("merkle root", samples))

    # --- manifest build + canonical digest ---
    entries = tuple(
        ShardEntry(name=f"s{i}", index=i, size=len(c), digest_hex=d.hex())
        for i, (c, d) in enumerate(zip(sealed_ref, digests)))
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        m = Manifest(job_id=job_id, epoch=0, step=1000, seal_incarnation=0,
                     shards=entries, layout={})
        m.digest()
        samples.append((time.perf_counter() - t0) * 1000)
    results.append(_stats("manifest build + H(M)", samples))

    # --- anchor append (LOCAL TEST DOUBLE -- not the real anchor) ---
    anchor = LocalFileAnchor(os.path.join(tmpdir, "bench-ledger.jsonl"),
                             b"bench-identity-key-000000000000")
    from ..anchor import CommitRecord
    samples = []
    for r in range(reps):
        t0 = time.perf_counter()
        rec = anchor.append(CommitRecord(m.digest().hex(), 1000 + r, 0))
        anchor.verify_receipt(rec)
        samples.append((time.perf_counter() - t0) * 1000)
    results.append(_stats("anchor append + verify (LOCAL DOUBLE)", samples))

    return {
        "config": {
            "total_mib": total_mib,
            "shard_count": shard_count,
            "per_shard_bytes": per_shard,
            "reps": reps,
        },
        "provenance": {
            "sealpoint_version": __version__,
            "git_commit": _git_commit(),
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime()),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
        },
        "caveats": [
            "Phase-one GPU-to-CVM snapshot NOT measured here (needs the "
            "real confidential a3-highgpu-1g instance).",
            "Cloud Storage upload NOT measured here (needs a real bucket "
            "and the instance's 25 Gbps interface).",
            "Anchor timing is a LOCAL FILE TEST DOUBLE, not CCF/Nimble on "
            "n2d SEV-SNP; it is a lower bound and must never be reported "
            "as the anchor latency the paper claims.",
        ],
        "timings": [asdict(t) for t in results],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mb", type=int, default=64,
                    help="total payload size in MiB (default 64)")
    ap.add_argument("--shards", type=int, default=8)
    ap.add_argument("--reps", type=int, default=5,
                    help="repetitions (paper requires >=5 seeds)")
    ap.add_argument("--out", default="results_raw/commit_cost.json")
    args = ap.parse_args()

    import tempfile
    with tempfile.TemporaryDirectory(prefix="sealpoint-bench-") as tmp:
        data = bench(args.mb, args.shards, args.reps, tmp)

    print(f"\nSealPoint RQ1 commit-cost decomposition")
    print(f"payload {args.mb} MiB in {args.shards} shards, "
          f"{args.reps} reps\n")
    print(f"{'stage':<38} {'mean ms':>10} {'sd':>8} {'MiB/s':>10}")
    print("-" * 70)
    for t in data["timings"]:
        tput = f"{t['throughput_mib_s']:.1f}" if t["throughput_mib_s"] \
            else "-"
        print(f"{t['label']:<38} {t['mean_ms']:>10.2f} "
              f"{t['stdev_ms']:>8.2f} {tput:>10}")

    siv = next(t for t in data["timings"]
               if t["label"].startswith("seal AES-256-GCM-SIV"))
    gcm = next(t for t in data["timings"]
               if t["label"].startswith("seal AES-256-GCM ("))
    if gcm["mean_ms"] > 0:
        print(f"\nmisuse-resistance price (SIV/GCM): "
              f"{siv['mean_ms'] / gcm['mean_ms']:.2f}x")

    print("\ncaveats:")
    for c in data["caveats"]:
        print(f"  - {c}")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
