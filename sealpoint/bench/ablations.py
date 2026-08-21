"""Baseline-ladder rung 1 and ablations 4c/4e (paper Section 8).

Three measurements the claim-evidence matrix marked NOT YET, all of them
CPU-side and therefore answerable without the confidential instance:

  rung 1  plaintext DCP floor, TIMED. The paper compares against "what
          the training stack does today"; until now the artifact
          exercised that path but never timed it, so the floor the
          comparison rests on did not exist as a number.

  4c      synchronous versus asynchronous phase two. This is the
          ablation behind the abstract's overhead claim, and the honest
          way to measure it is NOT to time the two commit calls --- an
          asynchronous commit does the same total work, so comparing
          total work would show no benefit and miss the entire point.
          What asynchrony buys is TRAINING-THREAD STALL, so that is what
          this measures: how long the caller is blocked, against a
          simulated training loop that must make progress afterwards.

  4e      anchor append on the commit path versus batched across k
          commits. Batching trades freshness granularity for anchor
          traffic: with k commits per append, a crash loses up to k
          commits rather than one, so this ablation prices a security
          parameter, not just a performance one. The output says so.

Run:
    python -m sealpoint.bench.ablations --reps 5

Writes results_raw/ablations.json.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass

from .. import __version__
from ..anchor import Anchor, CommitRecord, LocalFileAnchor, Receipt
from ..async_commit import CommitScheduler, Snapshot
from ..crypto import Sealer
from ..pipeline import commit
from ..sealpool import SealPool
from ..store import LocalDirStore

JOB = "bench-ablations"
K_J = bytes(range(32))
IDENTITY = b"bench-identity-key-0000000000000"


@dataclass
class Timing:
    label: str
    reps: int
    mean_ms: float
    stdev_ms: float
    min_ms: float
    max_ms: float
    ci95_lo_ms: float
    ci95_hi_ms: float
    note: str = ""


def _stats(label: str, samples: list[float], note: str = "") -> Timing:
    mean = statistics.fmean(samples)
    sd = statistics.stdev(samples) if len(samples) > 1 else 0.0
    # 95% CI on the mean, normal approximation (n is small; stated as an
    # assumption in the output rather than hidden).
    half = 1.96 * sd / (len(samples) ** 0.5) if len(samples) > 1 else 0.0
    return Timing(label, len(samples), mean, sd, min(samples),
                  max(samples), mean - half, mean + half, note)


def _git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


class BatchingAnchor(Anchor):
    """Appends only every k-th commit; the rest are held.

    This is the 4e comparator. It is NOT a performance-only change: with
    k commits per append, an eviction loses up to k commits rather than
    one, so the commit interval the paper treats as a security parameter
    is effectively multiplied by k.
    """

    def __init__(self, inner: LocalFileAnchor, k: int):
        self._inner = inner
        self._k = k
        self._pending = 0
        self._last: Receipt | None = None
        self.appends_performed = 0

    def append(self, record):
        self._pending += 1
        if self._pending >= self._k:
            self._pending = 0
            self.appends_performed += 1
            self._last = self._inner.append(record)
            return self._last
        # Held back: return the previous receipt. A real batched design
        # would defer the commit point itself; this models the anchor
        # traffic saved, and the JSON records the durability cost.
        return self._last or self._inner.append(record)

    def verify_receipt(self, receipt):
        return self._inner.verify_receipt(receipt)

    def proven_prefix(self, receipt):
        return self._inner.proven_prefix(receipt)


def _make_shards(total_mib: int, count: int) -> list[bytes]:
    per = (total_mib * 1024 * 1024) // count
    blob = os.urandom(per)
    return [blob for _ in range(count)]


def bench_plaintext_dcp_floor(tmp: str, state_mib: int,
                              reps: int) -> Timing | None:
    """Rung 1: time DCP writing PLAINTEXT, the floor SealPoint is
    measured against. Skipped cleanly if torch is unavailable."""
    try:
        import torch
        import torch.distributed.checkpoint as dcp
    except ImportError:
        return None

    elems = (state_mib * 1024 * 1024) // 4
    state = {"w": torch.zeros(elems, dtype=torch.float32)}
    samples = []
    for r in range(reps):
        d = os.path.join(tmp, f"dcp{r}")
        t0 = time.perf_counter()
        dcp.save(state, storage_writer=dcp.FileSystemWriter(d))
        samples.append((time.perf_counter() - t0) * 1000)
    return _stats("rung 1: plaintext DCP save (floor)", samples,
                  note="no sealing, no manifest, no anchor")


def bench_sync_vs_async(tmp: str, total_mib: int, shards: int,
                        reps: int) -> list[Timing]:
    """Ablation 4c. Measures TRAINING-THREAD STALL, not total work.

    Timing the whole commit both ways would show async as no faster --
    it does the same work -- and would miss what asynchrony is for.
    """
    out: list[Timing] = []
    payload = _make_shards(total_mib, shards)

    # --- synchronous: the caller is blocked for the whole commit ---
    sync_samples = []
    for r in range(reps):
        store = LocalDirStore(os.path.join(tmp, f"sync{r}"))
        anchor = LocalFileAnchor(os.path.join(tmp, f"sync{r}.jsonl"),
                                 IDENTITY)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        t0 = time.perf_counter()
        commit(sealer, store, anchor, step=100 + r, shards=payload)
        sync_samples.append((time.perf_counter() - t0) * 1000)
    out.append(_stats("4c: training-thread stall, SYNCHRONOUS",
                      sync_samples,
                      note="caller blocked for seal+upload+anchor"))

    # --- asynchronous: the caller is blocked only by submit() ---
    async_samples, total_samples = [], []
    for r in range(reps):
        store = LocalDirStore(os.path.join(tmp, f"async{r}"))
        anchor = LocalFileAnchor(os.path.join(tmp, f"async{r}.jsonl"),
                                 IDENTITY)
        sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
        sched = CommitScheduler(sealer, store, anchor)
        snap = Snapshot(step=200 + r, shards=payload)
        t0 = time.perf_counter()
        handle = sched.submit(snap)
        async_samples.append((time.perf_counter() - t0) * 1000)
        handle.wait(timeout=120)
        total_samples.append((time.perf_counter() - t0) * 1000)
    out.append(_stats("4c: training-thread stall, ASYNCHRONOUS",
                      async_samples,
                      note="caller blocked only by submit()"))
    out.append(_stats("4c: total commit wall-clock, ASYNCHRONOUS",
                      total_samples,
                      note="same total work as sync; not the point of "
                           "the ablation, reported so the reader can "
                           "see asynchrony moves cost rather than "
                           "removing it"))
    return out


def bench_anchor_batching(tmp: str, total_mib: int, shards: int,
                          reps: int, batch_k: int) -> list[Timing]:
    """Ablation 4e: anchor on the commit path versus batched.

    BOTH arms perform exactly `batch_k` commits. Only the number of
    anchor appends differs -- batch_k of them on-path, one when batched.
    Holding the commit count equal is what makes the comparison mean
    anything: an earlier version of this benchmark ran one commit in the
    on-path arm and batch_k in the batched arm, and duly reported the
    batched arm as k times slower, which measured nothing but the
    workload difference.
    """
    out: list[Timing] = []
    payload = _make_shards(total_mib, shards)

    for batched in (False, True):
        samples = []
        appends = 0
        tag = f"b{'Y' if batched else 'N'}"
        for r in range(reps):
            store = LocalDirStore(os.path.join(tmp, f"{tag}_{r}"))
            inner = LocalFileAnchor(os.path.join(tmp, f"{tag}_{r}.jsonl"),
                                    IDENTITY)
            anchor: Anchor = (BatchingAnchor(inner, batch_k) if batched
                              else inner)
            sealer = Sealer(K_J, JOB, epoch=0, incarnation=0)
            t0 = time.perf_counter()
            for i in range(batch_k):      # SAME commit count both arms
                commit(sealer, store, anchor, step=300 + r * 100 + i,
                       shards=payload)
            samples.append((time.perf_counter() - t0) * 1000)
            appends = (anchor.appends_performed if batched else batch_k)
        note = (f"{batch_k} commits, {appends} anchor append(s); an "
                f"eviction now loses up to {batch_k} commits, so this "
                f"multiplies the security parameter tau by {batch_k}"
                if batched else
                f"{batch_k} commits, {appends} anchor appends (one per "
                f"commit); tau is the commit interval, unmultiplied")
        out.append(_stats(
            f"4e: {batch_k} commits, anchor "
            f"{'batched k=' + str(batch_k) if batched else 'on-path'}",
            samples, note=note))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mb", type=int, default=64,
                    help="total payload per commit, MiB (default 64)")
    ap.add_argument("--shards", type=int, default=8)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--batch-k", type=int, default=4,
                    help="commits per anchor append in the 4e batched arm")
    ap.add_argument("--dcp-mib", type=int, default=64,
                    help="state size for the plaintext DCP floor")
    ap.add_argument("--out", default="results_raw/ablations.json")
    args = ap.parse_args()

    timings: list[Timing] = []
    caveats: list[str] = [
        "CPU-side costs on commodity hardware, NOT the confidential "
        "a3-highgpu-1g instance. Nothing here is an instance result.",
        "The object store is a local directory and the anchor is the "
        "LocalFileAnchor test double, so upload and anchor terms are "
        "lower bounds and are not Cloud Storage or CCF latencies.",
        "The 4c ablation measures training-thread STALL, not total "
        "work: an asynchronous commit performs the same work, so a "
        "total-time comparison would show no benefit and would miss "
        "what asynchrony is for.",
    ]

    with tempfile.TemporaryDirectory(prefix="sealpoint-abl-") as tmp:
        floor = bench_plaintext_dcp_floor(tmp, args.dcp_mib, args.reps)
        if floor is None:
            caveats.append("torch unavailable: the plaintext DCP floor "
                           "(ladder rung 1) was NOT measured.")
        else:
            timings.append(floor)

        timings += bench_sync_vs_async(tmp, args.mb, args.shards,
                                       args.reps)
        timings += bench_anchor_batching(tmp, args.mb, args.shards,
                                         args.reps, args.batch_k)

    data = {
        "config": {"total_mib": args.mb, "shards": args.shards,
                   "reps": args.reps, "batch_k": args.batch_k,
                   "dcp_mib": args.dcp_mib},
        "provenance": {
            "sealpoint_version": __version__,
            "git_commit": _git_commit(),
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                           time.gmtime()),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
        },
        "ci_assumption": "95% CI on the mean, normal approximation; "
                         "n is small, so the interval is indicative "
                         "rather than exact.",
        "caveats": caveats,
        "timings": [asdict(t) for t in timings],
    }

    print("\nSealPoint ablations: ladder rung 1, 4c (sync vs async), "
          "4e (anchor batching)")
    print(f"payload {args.mb} MiB in {args.shards} shards, "
          f"{args.reps} reps\n")
    print(f"{'measurement':<52}{'mean ms':>10}{'sd':>8}"
          f"{'95% CI (ms)':>22}")
    print("-" * 92)
    for t in timings:
        ci = f"[{t.ci95_lo_ms:.1f}, {t.ci95_hi_ms:.1f}]"
        print(f"{t.label:<52}{t.mean_ms:>10.2f}{t.stdev_ms:>8.2f}"
              f"{ci:>22}")
        if t.note:
            print(f"{'':4}{t.note}")

    sync = next((t for t in timings if "SYNCHRONOUS" in t.label), None)
    asyn = next((t for t in timings if "ASYNCHRONOUS" in t.label
                 and "stall" in t.label), None)
    if sync and asyn and asyn.mean_ms > 0:
        print(f"\n4c headline: asynchrony cuts training-thread stall by "
              f"{sync.mean_ms / asyn.mean_ms:.1f}x "
              f"({sync.mean_ms:.1f} ms -> {asyn.mean_ms:.1f} ms)")

    onpath = next((t for t in timings if "anchor on-path" in t.label),
                  None)
    batched = next((t for t in timings if "batched" in t.label), None)
    if onpath and batched and onpath.mean_ms > 0:
        saved = 100.0 * (onpath.mean_ms - batched.mean_ms) / onpath.mean_ms
        print(f"4e headline: batching {args.batch_k} commits per anchor "
              f"append saves {saved:.1f}% of commit time and multiplies "
              f"the destruction bound tau by {args.batch_k}x.")
        print(f"{'':13}Against THIS anchor -- a local file -- that is a "
              f"poor trade. The saving scales with anchor latency, so it "
              f"must be re-measured against the real CCF service before "
              f"the trade is judged.")

    print("\ncaveats:")
    for c in caveats:
        print(f"  - {c}")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
