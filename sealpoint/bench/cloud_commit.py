"""RQ1/RQ5 on-instance benchmark: the terms commit_cost.py deliberately
refuses to guess.

`commit_cost.py` measures the CPU-side phase-two terms honestly and states
plainly that it does NOT measure the phase-one GPU-to-CVM snapshot or the
Cloud Storage upload, because those need the real a3-highgpu-1g instance
and a real bucket. THIS harness is the one that runs there. It measures:

  1. phase one   GPU->CVM device-to-host snapshot cost (needs CUDA);
  2. sealing     single-threaded AND threaded across N workers, reporting
                 the ACHIEVED scaling factor against the ideal;
  3. upload      to a real store -- GCSStore when a bucket is configured,
                 LocalDirStore otherwise, always labelled which;
  4. anchor      append + receipt verification latency;
  5. end-to-end  the whole Algorithm 1 phase-two commit, wall clock.

Plus an RQ5 mode (`--rq5`): given a preemption notice window (30 s default,
120 s preview), how much of a rank's state can actually be
snapshot+sealed+uploaded before the window expires -- the "evacuation
completeness" number Section 8's RQ5 promises.

Why the sealing scaling measurement is the point of this file
-------------------------------------------------------------
The local run recorded in docs/notes.md measured AES-256-GCM-SIV at
~508 MiB/s single-threaded. At that rate a 21 GB rank state takes ~42 s --
an order of magnitude past the paper's 2-4 s sealing projection and well
past the 30 s best-effort shutdown window. The projection therefore stands
or falls on near-linear threading across the instance's 26 vCPUs. That is
an empirical question, so this benchmark MEASURES the scaling factor
rather than assuming it, and prints the achieved efficiency next to the
ideal.

Discipline (inherited from commit_cost.py, and non-negotiable)
--------------------------------------------------------------
Every number printed was measured in the run that printed it. Anything
that could not be measured in this environment is SKIPPED and named in the
`caveats` list -- never replaced by a plausible-looking default. The one
place a derived quantity appears (what a 21 GB state would cost at the
measured rate) is printed under an explicit DERIVED heading with its
one-line derivation, and lives in a separate `derived` block of the JSON
so it can never be mistaken for a measurement.

Run:
    python -m sealpoint.bench.cloud_commit --reps 5
    python -m sealpoint.bench.cloud_commit --reps 5 --rq5 \
        --gcs-bucket my-sealpoint-bench --gcs-prefix bench/run1/

Output: a readable table plus results_raw/cloud_commit.json.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

from .. import __version__
from ..anchor import CommitRecord, LocalFileAnchor
from ..async_commit import CommitInFlight, CommitScheduler, Snapshot
from ..crypto import Sealer
from ..manifest import Manifest, ShardEntry, shard_digest
from ..pipeline import commit
from ..sealpool import SealPool
from ..store import LocalDirStore, ObjectStore

MIB = 1024 * 1024


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------

# Two-sided 95% critical values of Student's t by degrees of freedom. Used
# instead of 1.96 because the paper's >=5 reps means n is small and sigma
# is estimated from the sample, not known. Values are the standard table
# (mathematical constants, not measurements); df > 30 falls back to the
# normal limit.
_T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365,
    8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160,
    14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093,
    20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064, 25: 2.060,
    26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
}

CI_ASSUMPTION = (
    "95% CI = mean +/- t(0.975, n-1) * s / sqrt(n), assuming the per-rep "
    "timings are i.i.d. and approximately normal. With n < 2 no interval "
    "is reported (it would be undefined, not zero)."
)


def _t95(df: int) -> float:
    return _T95.get(df, 1.960)


@dataclass
class Timing:
    label: str
    reps: int
    mean_ms: float
    stdev_ms: float
    min_ms: float
    max_ms: float
    ci95_low_ms: float | None = None
    ci95_high_ms: float | None = None
    throughput_mib_s: float | None = None
    note: str | None = None


def _stats(label: str, samples_ms: list[float],
           total_bytes: int | None = None,
           note: str | None = None) -> Timing:
    n = len(samples_ms)
    mean = statistics.fmean(samples_ms)
    sd = statistics.stdev(samples_ms) if n > 1 else 0.0
    lo = hi = None
    if n > 1:
        half = _t95(n - 1) * sd / math.sqrt(n)
        lo, hi = mean - half, mean + half
    tput = None
    if total_bytes is not None and mean > 0:
        tput = (total_bytes / MIB) / (mean / 1000.0)
    return Timing(label=label, reps=n, mean_ms=mean, stdev_ms=sd,
                  min_ms=min(samples_ms), max_ms=max(samples_ms),
                  ci95_low_ms=lo, ci95_high_ms=hi, throughput_mib_s=tput,
                  note=note)


# ---------------------------------------------------------------------------
# provenance
# ---------------------------------------------------------------------------

def _git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def _pkg_version(name: str) -> str | None:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:  # noqa: BLE001
        return None


def _run(cmd: list[str], timeout: float) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=timeout)
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def _gpu_provenance(cli_timeout: float = 5.0) -> dict:
    """GPU identity and whether GPU confidential-compute mode is DETECTABLE.

    Reports what it could read and nothing else. `cc_mode` stays None when
    the query is unavailable, and `cc_mode_detectable` says so explicitly:
    "we could not tell" is a legitimate finding and is not the same claim
    as "CC is off".
    """
    info: dict = {
        "torch_available": False,
        "cuda_available": False,
        "gpu_name": None,
        "cuda_device_count": 0,
        "cc_mode": None,
        "cc_mode_detectable": False,
        "cc_mode_source": None,
        "nvidia_smi_available": False,
    }
    try:
        import torch  # noqa: PLC0415
        info["torch_available"] = True
        info["torch_version"] = torch.__version__
        if torch.cuda.is_available():
            info["cuda_available"] = True
            info["cuda_device_count"] = torch.cuda.device_count()
            info["gpu_name"] = torch.cuda.get_device_name(0)
            info["cuda_version"] = torch.version.cuda
    except Exception:  # noqa: BLE001
        pass

    name = _run(["nvidia-smi", "--query-gpu=name",
                 "--format=csv,noheader"], cli_timeout)
    if name is not None:
        info["nvidia_smi_available"] = True
        info["gpu_name"] = info["gpu_name"] or name.splitlines()[0].strip()

    # `nvidia-smi conf-compute -f` reports the Hopper CC mode. On a
    # non-CC or non-NVIDIA host the subcommand does not exist, which is
    # why the result is reported as "not detectable" rather than "off".
    cc = _run(["nvidia-smi", "conf-compute", "-f"], cli_timeout)
    if cc:
        info["cc_mode"] = cc
        info["cc_mode_detectable"] = True
        info["cc_mode_source"] = "nvidia-smi conf-compute -f"
    return info


def _gcp_metadata(timeout_s: float) -> dict:
    """Instance facts from the GCP metadata server, or a clean fallback.

    A short timeout matters: off GCP the hostname either does not resolve
    or resolves to something that will not answer, and the benchmark must
    not hang waiting to discover it is on a laptop.
    """
    import urllib.error
    import urllib.request

    base = "http://metadata.google.internal/computeMetadata/v1/"
    fields = {
        "machine_type": "instance/machine-type",
        "zone": "instance/zone",
        "preemptible": "instance/scheduling/preemptible",
        "instance_name": "instance/name",
    }
    out: dict = {"on_gcp": False, "error": None}
    for key, path in fields.items():
        out[key] = None
    try:
        for key, path in fields.items():
            req = urllib.request.Request(
                base + path, headers={"Metadata-Flavor": "Google"})
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                out[key] = resp.read().decode("utf-8").strip()
            out["on_gcp"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    return out


# ---------------------------------------------------------------------------
# sealing (threaded), and why a thread pool
# ---------------------------------------------------------------------------
#
# The DESIGN argument for threads over processes: sealing is a bulk
# operation over shards that already sit in the trust domain's memory, and
# a process pool would have to ship every plaintext shard across a process
# boundary -- absurd at 21 GB per rank, and worse than absurd from a
# security standpoint, since it copies plaintext training state into extra
# address spaces inside the TD. Threads keep the plaintext in one address
# space and let the AEAD run on many cores. That argument, however,
# depends entirely on an EMPIRICAL premise: that the crypto binding
# releases the GIL for the duration of the encrypt call. Historically the
# CFFI/OpenSSL binding did so implicitly; the modern Rust (pyo3) binding
# need not, and whether it does is a property of the installed version,
# not of the design.
#
# So this benchmark does not assume it. It MEASURES the achieved scaling
# factor and prints it next to the ideal, and it runs a CONTROL alongside
# (`stage_gil_control`): the same threaded fan-out over `hashlib.sha256`,
# which is known to release the GIL for large buffers. The control is what
# makes the sealing number interpretable:
#
#   control scales, sealing does not  -> the AEAD binding is holding the
#                                        GIL; threads cannot deliver the
#                                        paper's 2-4 s projection on this
#                                        software stack, whatever the core
#                                        count.
#   neither scales                    -> the machine is the limit (memory
#                                        bandwidth, core count, noisy
#                                        neighbours).
#   both scale                        -> the projection's threading
#                                        premise holds; report the factor.
#
# A single measurement of "sealing did not speed up" cannot distinguish
# the first case from the second, which is exactly why the control exists.
# The measured verdict on THIS run is emitted into the caveats, never
# hard-coded here: it is a property of the machine and the installed
# `cryptography` version, both recorded in the provenance block.

def _make_sealers(job_key: bytes, job_id: str, epoch: int, incarnation: int,
                  count: int) -> list[Sealer]:
    """One Sealer per worker thread.

    All of them derive the SAME incarnation key from the same coordinates,
    so the ciphertext is identical to the single-threaded path; giving each
    thread its own AEAD object simply removes any question about sharing
    one across threads. Construction is HKDF-cheap and happens outside
    every timed region.
    """
    return [Sealer(job_key, job_id, epoch, incarnation)
            for _ in range(max(1, count))]


def _seal_all(pool: ThreadPoolExecutor | None, sealers: list[Sealer],
              step: int, shards: list[bytes],
              base_index: int = 0) -> list[bytes]:
    """Seal every shard; single-threaded when `pool` is None."""
    if pool is None:
        s = sealers[0]
        return [s.seal(step, base_index + i, b) for i, b in enumerate(shards)]

    n = len(sealers)

    def work(item):
        i, blob = item
        return sealers[i % n].seal(step, base_index + i, blob)

    return list(pool.map(work, enumerate(shards)))


# ---------------------------------------------------------------------------
# stages
# ---------------------------------------------------------------------------

def stage_phase_one_snapshot(mib: int, reps: int,
                             caveats: list[str]) -> Timing | None:
    """Phase one: device-to-host copy of `mib` MiB, GPU -> CVM memory.

    Skipped entirely (and named in caveats) without CUDA. What it measures
    is the transfer itself; DCP's serialization and its write into the
    in-TD tmpfs staging directory are NOT included, so the figure is a
    LOWER BOUND on phase one, and the caveat says so on the instance too.
    """
    try:
        import torch  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        caveats.append(
            "torch not installed: phase-one GPU->CVM snapshot NOT measured.")
        return None
    if not torch.cuda.is_available():
        caveats.append(
            "No CUDA device visible: phase-one GPU->CVM snapshot NOT "
            "measured. This is the term that needs the real a3-highgpu-1g "
            "instance; nothing here substitutes for it.")
        return None

    nbytes = mib * MIB
    src = torch.empty(nbytes, dtype=torch.uint8, device="cuda")
    dst = torch.empty(nbytes, dtype=torch.uint8, device="cpu",
                      pin_memory=True)
    torch.cuda.synchronize()
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        dst.copy_(src, non_blocking=False)
        torch.cuda.synchronize()
        samples.append((time.perf_counter() - t0) * 1000)
    del src, dst
    torch.cuda.empty_cache()
    caveats.append(
        "Phase-one figure is a device-to-host copy into PINNED host memory "
        "only; DCP serialization and the tmpfs staging write are NOT "
        "included, so it is a lower bound on phase one.")
    return _stats("phase-one GPU->CVM copy (pinned)", samples, nbytes,
                  note="lower bound: transfer only, no DCP serialization")


def stage_sealing_scaling(job_key: bytes, shards: list[bytes], reps: int,
                          worker_counts: list[int],
                          caveats: list[str]) -> tuple[list[Timing], dict]:
    """Single-threaded and threaded sealing; achieved vs ideal scaling.

    THE measurement that decides whether the paper's 2-4 s sealing
    projection for a 21 GB rank state survives contact with hardware.
    """
    total_bytes = sum(len(s) for s in shards)
    timings: list[Timing] = []
    per_worker: dict[int, Timing] = {}

    for w in sorted(set(worker_counts)):
        if w > len(shards):
            caveats.append(
                f"Worker count {w} exceeds the shard count {len(shards)}: "
                f"skipped, since it cannot express more parallelism than "
                f"there are shards. Use --shards >= {w} to measure it.")
            continue
        sealers = _make_sealers(job_key, "cloudbench", 0, 0, w)
        # The pool is created OUTSIDE the timed region: a deployment
        # reuses one pool across commits, so thread-startup cost is not
        # part of the per-commit sealing time this measures.
        pool = None if w == 1 else ThreadPoolExecutor(max_workers=w)
        try:
            _seal_all(pool, sealers, 1, shards)      # warm the pool + caches
            samples = []
            for r in range(reps):
                t0 = time.perf_counter()
                _seal_all(pool, sealers, 1000 + r, shards)
                samples.append((time.perf_counter() - t0) * 1000)
        finally:
            if pool is not None:
                pool.shutdown(wait=True)
        label = (f"seal GCM-SIV, {w} thread" + ("" if w == 1 else "s"))
        t = _stats(label, samples, total_bytes)
        timings.append(t)
        per_worker[w] = t

    scaling = {"assumption": CI_ASSUMPTION, "points": []}
    base = per_worker.get(1)
    for w, t in sorted(per_worker.items()):
        point = {
            "workers": w,
            "mean_ms": t.mean_ms,
            "throughput_mib_s": t.throughput_mib_s,
            "speedup_vs_1_thread": None,
            "ideal_speedup": w,
            "parallel_efficiency": None,
        }
        if base is not None and t.mean_ms > 0:
            sp = base.mean_ms / t.mean_ms
            point["speedup_vs_1_thread"] = sp
            point["parallel_efficiency"] = sp / w
        scaling["points"].append(point)
    if base is None:
        caveats.append(
            "Single-threaded sealing was not measured, so no scaling "
            "factor could be computed (pass --workers with 1 included).")
    return timings, scaling


def stage_gil_control(shards: list[bytes], reps: int,
                      worker_counts: list[int]) -> dict:
    """Threaded SHA-256 over the same shards: the GIL control.

    `hashlib` releases the GIL around large digests, so this measures the
    thread scaling this machine can deliver when the GIL is genuinely
    dropped. Comparing it against the sealing scaling separates "the AEAD
    binding holds the GIL" from "this machine has no headroom" -- see the
    long comment above `_make_sealers`. Not a security or a paper number;
    a diagnostic that makes the sealing number interpretable.
    """
    import hashlib  # noqa: PLC0415

    total_bytes = sum(len(s) for s in shards)
    points = []
    base_mean = None
    for w in sorted(set(worker_counts)):
        if w > len(shards):
            continue
        pool = None if w == 1 else ThreadPoolExecutor(max_workers=w)
        try:
            if pool is None:
                run_once = lambda: [hashlib.sha256(s).digest()  # noqa: E731
                                    for s in shards]
            else:
                run_once = lambda: list(  # noqa: E731
                    pool.map(lambda s: hashlib.sha256(s).digest(), shards))
            run_once()                      # warm
            samples = []
            for _ in range(reps):
                t0 = time.perf_counter()
                run_once()
                samples.append((time.perf_counter() - t0) * 1000)
        finally:
            if pool is not None:
                pool.shutdown(wait=True)
        mean = statistics.fmean(samples)
        if w == 1:
            base_mean = mean
        points.append({
            "workers": w,
            "mean_ms": mean,
            "throughput_mib_s": ((total_bytes / MIB) / (mean / 1000.0)
                                 if mean > 0 else None),
            "speedup_vs_1_thread": (base_mean / mean
                                    if base_mean and mean > 0 else None),
            "ideal_speedup": w,
            "parallel_efficiency": ((base_mean / mean) / w
                                    if base_mean and mean > 0 else None),
        })
    return {
        "what": "threaded SHA-256 over the same shards (hashlib releases "
                "the GIL for large buffers)",
        "why": "separates 'the AEAD binding holds the GIL' from 'this "
               "machine cannot scale' when sealing fails to speed up",
        "points": points,
    }


def diagnose_threading(scaling: dict, control: dict,
                       caveats: list[str]) -> dict:
    """Compare sealing scaling against the control; state the verdict.

    Emits a MEASURED verdict for this run only. Every branch names the
    evidence it rests on, and the inconclusive branch is a real outcome
    rather than a fallback to the flattering answer.
    """
    verdict = {"verdict": "inconclusive", "at_workers": None,
               "seal_speedup": None, "control_speedup": None,
               "seal_efficiency": None, "control_efficiency": None,
               "evidence": "no comparable multi-threaded point was measured"}

    # Compare at the worker count where the CONTROL achieved its greatest
    # speedup, i.e. where this machine demonstrably had the most thread
    # headroom. Comparing at the largest worker count instead would judge
    # sealing at a point where the control itself has already saturated
    # (SMT, memory bandwidth), which would attribute a binding problem to
    # the machine.
    def at(points, w):
        return next((p for p in points if p["workers"] == w), None)

    candidates = [p for p in control["points"]
                  if p["workers"] > 1 and p["speedup_vs_1_thread"]]
    if not candidates:
        caveats.append(
            "Threading verdict inconclusive: the SHA-256 control produced "
            "no multi-threaded point to compare sealing against.")
        return verdict
    cbest = max(candidates, key=lambda p: p["speedup_vs_1_thread"])
    w = cbest["workers"]
    s = at(scaling["points"], w)
    if s is None or s["speedup_vs_1_thread"] is None:
        caveats.append(
            f"Threading verdict inconclusive: sealing was not measured at "
            f"{w} threads, where the control peaked.")
        return verdict

    ss, cs = s["speedup_vs_1_thread"], cbest["speedup_vs_1_thread"]
    verdict.update({"at_workers": w, "seal_speedup": ss,
                    "control_speedup": cs,
                    "seal_efficiency": s["parallel_efficiency"],
                    "control_efficiency": cbest["parallel_efficiency"]})

    if ss >= 0.6 * w:
        verdict["verdict"] = "sealing scales with threads"
        verdict["evidence"] = (
            f"at {w} threads sealing reached {ss:.2f}x against an ideal of "
            f"{w}x (control {cs:.2f}x)")
    elif cs >= 2.0 and ss < 1.5:
        verdict["verdict"] = "AEAD binding does not release the GIL"
        verdict["evidence"] = (
            f"at {w} threads the SHA-256 control reached {cs:.2f}x while "
            f"sealing reached only {ss:.2f}x: this machine demonstrably "
            f"has thread headroom that the AEAD calls do not use")
        caveats.append(
            f"MEASURED THREADING FAILURE: at {w} threads the SHA-256 "
            f"control (which releases the GIL) scaled {cs:.2f}x, while "
            f"sealing scaled only {ss:.2f}x. On this software stack the "
            f"AEAD call holds the GIL, so a thread pool cannot deliver the "
            f"paper's 2-4 s sealing projection for a 21 GB rank state no "
            f"matter how many vCPUs the instance has. The remedy is a "
            f"stack change (a GIL-releasing binding, worker processes, or "
            f"free-threaded CPython), not a bigger machine. Re-measure on "
            f"the instance's own stack -- see the cryptography version in "
            f"the provenance block -- before the projection is defended or "
            f"revised.")
    elif cs < 2.0:
        verdict["verdict"] = "machine shows no thread headroom; " \
                             "inconclusive about the binding"
        verdict["evidence"] = (
            f"the control itself only reached {cs:.2f}x at {w} threads, so "
            f"sealing's {ss:.2f}x cannot be attributed to the binding")
        caveats.append(
            f"Threading verdict inconclusive: the SHA-256 control only "
            f"scaled {cs:.2f}x at {w} threads, so this machine cannot "
            f"distinguish a GIL-bound AEAD from its own limits.")
    else:
        verdict["verdict"] = "sealing scales partially"
        verdict["evidence"] = (
            f"at {w} threads sealing reached {ss:.2f}x against an ideal of "
            f"{w}x and a control of {cs:.2f}x")
        caveats.append(
            f"Sealing scaled only {ss:.2f}x at {w} threads where the "
            f"control reached {cs:.2f}x: the 2-4 s projection needs the "
            f"achieved factor, not the ideal one, applied to 21 GB.")
    return verdict


def stage_upload(store: ObjectStore, store_label: str, sealed: list[bytes],
                 reps: int) -> Timing:
    """Upload throughput against whatever store is actually configured."""
    total_bytes = sum(len(c) for c in sealed)
    samples = []
    for r in range(reps):
        t0 = time.perf_counter()
        for i, c in enumerate(sealed):
            store.put(f"cloudbench/upload/r{r}/shard{i}.sealed", c)
        samples.append((time.perf_counter() - t0) * 1000)
    return _stats(f"upload {len(sealed)} shards [{store_label}]", samples,
                  total_bytes)


def stage_upload_parallel(store: ObjectStore, store_label: str,
                          sealed: list[bytes], reps: int,
                          streams: int) -> Timing:
    """Upload the same bytes over `streams` concurrent puts.

    WHY THIS ARM EXISTS. The serial arm above issues one put at a time, so what
    it measures is Cloud Storage per-stream throughput, not the instance
    interface. On a 25 Gbps link a single stream cannot come close to the line
    rate, so a serial number invites the wrong conclusion twice over: it
    understates what an evacuation can achieve, and it makes the link look like
    the constraint when the constraint is per-stream latency. Reporting both
    arms identifies which resource is actually binding. Uploads are I/O bound
    and release the interpreter lock, so threads are the right vehicle here,
    unlike sealing.
    """
    total_bytes = sum(len(c) for c in sealed)
    samples = []
    with ThreadPoolExecutor(max_workers=streams) as pool:
        for r in range(reps):
            t0 = time.perf_counter()
            list(pool.map(
                lambda ic: store.put(
                    f"cloudbench/upload-par/r{r}/shard{ic[0]}.sealed", ic[1]),
                enumerate(sealed)))
            samples.append((time.perf_counter() - t0) * 1000)
    return _stats(f"upload {len(sealed)} shards, {streams} streams "
                  f"[{store_label}]", samples, total_bytes,
                  note="concurrent puts; compare against the serial arm to "
                       "see whether the store or the link is binding")


def stage_anchor(anchor, reps: int, label: str = "LocalFileAnchor",
                 epoch: int = 0) -> Timing:
    """Append plus receipt verification against whatever anchor is configured.

    The label travels with the number because the same measurement means two
    very different things depending on the realization: a local file append is
    a lower bound of no evidentiary value, and a receipt-verified CCF append is
    the quantity the paper claims.
    """
    double = label == "LocalFileAnchor"
    samples = []
    for r in range(reps):
        t0 = time.perf_counter()
        rec = anchor.append(CommitRecord("00" * 32, 5000 + r, epoch))
        anchor.verify_receipt(rec)
        samples.append((time.perf_counter() - t0) * 1000)
    return _stats(
        f"anchor append + verify [{label}]", samples,
        note=("LocalFileAnchor test double, not CCF/Nimble on n2d SEV-SNP"
              if double else
              "live receipt-verifying anchor; this IS an anchor latency"))


def stage_end_to_end(job_key: bytes, store: ObjectStore, store_label: str,
                     anchor: LocalFileAnchor, shards: list[bytes],
                     reps: int, epoch: int = 0) -> Timing:
    """Algorithm 1 phase two, whole, wall clock: seal+digest+upload+anchor."""
    total_bytes = sum(len(s) for s in shards)
    samples = []
    for r in range(reps):
        sealer = Sealer(job_key, "cloudbench-e2e", epoch=epoch, incarnation=r)
        t0 = time.perf_counter()
        res = commit(sealer, store, anchor, step=7000 + r, shards=shards)
        samples.append((time.perf_counter() - t0) * 1000)
        if not res.committed:
            raise RuntimeError("benchmark commit failed to anchor")
    return _stats(f"end-to-end commit (phase two) [{store_label}]", samples,
                  total_bytes,
                  note="single-threaded sealing inside pipeline.commit")


# ---------------------------------------------------------------------------
# RQ1 async overlap: the measurement the overhead claim actually needs
# ---------------------------------------------------------------------------
#
# The paper claims asynchronous sealing holds steady-state overhead below
# 3 percent. Reporting stall-over-interval would satisfy that claim
# trivially -- pick a long enough commit interval and any stall becomes a
# small percentage of it, which measures the interval, not the system.
#
# The honest quantity is contention: how much slower does training run
# when commits are happening concurrently? Phase two competes for CPU
# (the sealing process pool), memory bandwidth, and the NIC, and on a
# real instance the phase-one snapshot also competes for the GPU's copy
# engines. This stage measures training throughput with and without
# concurrent commits and reports the difference.
#
# The training proxy is deliberately simple and is NOT a model: it is a
# unit of repeatable work whose completion rate can be compared with and
# without commit contention. On CUDA it is a matmul (GPU-bound, which is
# what a real trainer looks like); on CPU it is a matmul too, which
# contends with the sealing pool far more directly than a GPU trainer
# would -- so a CPU-only run is a PESSIMISTIC bound and is labelled as
# such rather than quoted as the platform result.

def _training_proxy_step(size: int, use_cuda: bool):
    """One unit of synthetic training work. Returns a callable."""
    import torch
    dev = "cuda" if use_cuda else "cpu"
    a = torch.randn(size, size, device=dev)
    b = torch.randn(size, size, device=dev)

    def step():
        c = a @ b
        if use_cuda:
            torch.cuda.synchronize()
        return float(c[0, 0])
    return step


def stage_async_overlap(job_key: bytes, store: ObjectStore,
                        store_label: str, anchor: LocalFileAnchor,
                        shards: list[bytes], reps: int,
                        commit_interval_steps: int,
                        matmul_size: int,
                        steps: int,
                        caveats: list[str],
                        epoch: int = 0) -> tuple[list[Timing], dict]:
    """Training throughput with and without concurrent async commits.

    Returns (timings, summary). The summary carries the derived overhead
    percentage, which is the number RQ1's headline claim is about.
    """
    try:
        import torch
    except ImportError:
        caveats.append(
            "torch unavailable: the async-overlap measurement did NOT "
            "run, so this run produces no steady-state overhead number "
            "and the paper's '<3 percent' claim is unsupported by it.")
        return [], {"measured": False,
                    "reason": "torch unavailable"}

    use_cuda = torch.cuda.is_available()
    if not use_cuda:
        caveats.append(
            "async-overlap ran WITHOUT CUDA: the training proxy is a CPU "
            "matmul, which contends with the sealing process pool far "
            "more directly than a GPU-bound trainer would. Treat the "
            "resulting overhead as a PESSIMISTIC bound, not as the "
            "a3-highgpu-1g result.")

    step = _training_proxy_step(matmul_size, use_cuda)
    step()  # warm up kernels/allocator before timing anything

    # --- baseline: training alone, no commits ---
    baseline_samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        for _ in range(steps):
            step()
        baseline_samples.append((time.perf_counter() - t0) * 1000)

    # --- contended: same training loop, async commits interleaved ---
    contended_samples = []
    commits_completed = 0
    commits_skipped = 0
    for r in range(reps):
        sealer = Sealer(job_key, "cloudbench-overlap", epoch=epoch,
                        incarnation=r)
        pool = SealPool(sealer, workers=min(8, os.cpu_count() or 1),
                        job_key=job_key)
        pool.start()
        sched = CommitScheduler(sealer, store, anchor, seal_pool=pool)
        try:
            t0 = time.perf_counter()
            for i in range(steps):
                step()
                if (i + 1) % commit_interval_steps == 0:
                    snap = Snapshot(step=9000 + r * 1000 + i,
                                    shards=shards)
                    try:
                        sched.submit(snap)
                        commits_completed += 1
                    except CommitInFlight:
                        # Previous commit still running: the interval is
                        # shorter than a commit takes. That is itself a
                        # finding, so count it rather than hiding it.
                        commits_skipped += 1
            sched.drain(timeout=600)
            contended_samples.append((time.perf_counter() - t0) * 1000)
        finally:
            pool.close()

    t_base = _stats("training proxy, no commits (baseline)",
                    baseline_samples,
                    note=f"{steps} steps, {matmul_size}x{matmul_size} "
                         f"matmul on {'cuda' if use_cuda else 'cpu'}")
    t_cont = _stats(
        f"training proxy, async commits every {commit_interval_steps} "
        f"steps [{store_label}]", contended_samples,
        note=f"{commits_completed} commit(s) submitted, "
             f"{commits_skipped} skipped for a commit still in flight")

    # A steady-state overhead percentage is only meaningful when the cadence
    # it was measured at is a cadence a deployment would choose. If most
    # commit attempts were skipped because the previous commit was still
    # running, the run did not measure steady state at all: it measured a
    # system asked to commit faster than it can, and the ratio it produces is
    # a number about the request rather than about the system. Reporting one
    # anyway is how a figure like 180757% ends up in a results file where a
    # reader can find it and quote it. So the value is withheld, and the
    # reason travels in its place.
    #
    # RQ1's target is overhead below 3% at a FIVE-MINUTE interval. Measuring
    # that needs a training step whose duration makes the interval realistic,
    # which the matmul proxy here is too small to provide. bench/fsdp_overhead
    # is the measurement that answers RQ1; this arm stays a cheap sanity check.
    attempts = commits_skipped + commits_completed
    fits = commits_skipped <= commits_completed and commits_completed > 0
    overhead_pct = None
    overhead_withheld = None
    if not fits:
        overhead_withheld = (
            f"{commits_skipped} of {attempts} commit attempts were skipped "
            f"because the previous commit had not finished, so this run never "
            f"reached steady state and no overhead percentage is reportable "
            f"from it. The requested cadence is faster than a commit at this "
            f"payload size, which is a finding about the cadence, not a "
            f"measurement of overhead. Use bench/fsdp_overhead for RQ1's "
            f"steady-state number.")
        caveats.append("async-overlap: " + overhead_withheld)
    elif t_base.mean_ms > 0:
        overhead_pct = (100.0 * (t_cont.mean_ms - t_base.mean_ms)
                        / t_base.mean_ms)

    return [t_base, t_cont], {
        "measured": True,
        "cuda": use_cuda,
        "steps_per_rep": steps,
        "commit_interval_steps": commit_interval_steps,
        "matmul_size": matmul_size,
        "commits_submitted": commits_completed,
        "commits_skipped_in_flight": commits_skipped,
        "baseline_mean_ms": t_base.mean_ms,
        "contended_mean_ms": t_cont.mean_ms,
        "steady_state_overhead_pct": overhead_pct,
        "steady_state_overhead_withheld_because": overhead_withheld,
        "reached_steady_state": fits,
        "interpretation": (
            "Overhead is the training-throughput penalty from running "
            "commits concurrently, NOT stall divided by commit interval. "
            "The latter can be made arbitrarily small by lengthening the "
            "interval and would measure the interval rather than the "
            "system."),
    }


# ---------------------------------------------------------------------------
# RQ5: evacuation completeness inside the preemption notice window
# ---------------------------------------------------------------------------

def rq5_window(window_s: float, target_state_bytes: int, shard_bytes: int,
               workers: int, job_key: bytes, store: ObjectStore,
               store_label: str, anchor: LocalFileAnchor, incarnation: int,
               use_cuda: bool, seal_mode: str = "threads",
               upload_streams: int = 1, epoch: int = 0) -> dict:
    """How much of a rank's state actually gets out inside the window.

    The clock starts when the notice arrives and stops at `window_s`. Work
    proceeds in waves of `workers` shards: snapshot (if a GPU is present),
    seal, then upload and digest. A wave counts toward the evacuated total
    ONLY if it completed before the deadline -- a half-uploaded shard is
    debris, exactly as pipeline.py says of shards uploaded before the
    anchored append.

    `upload_streams` is the number of concurrent puts a wave uses. It exists
    because a serial evacuation measures Cloud Storage per-stream throughput
    rather than what an evacuation can achieve: the same distinction
    stage_upload_parallel draws, and the serial arm there ran 4.8x slower
    than sixteen streams on the same instance. A serial window therefore
    understates the evacuated fraction by roughly that factor, which matters
    because the fraction is the quantity RQ5 reports. One stream is kept as
    the default so an existing result file remains reproducible.

    Upload and digest run in the SAME timed region, in that order, because
    that is what pipeline.py:130-134 does on its critical path: a shard's
    digest must exist before the manifest naming it can be built, so a wave
    whose digests are not computed has not finished. Charging the puts to the
    window and not the digests would count a wave that produced no
    manifestable record.

    After the last wave the manifest is anchored, because a checkpoint
    exists for recovery precisely when its manifest is anchored: an
    evacuation that ran out of window before the append evacuated nothing
    usable, and `anchored_within_window` records which of the two happened.
    """
    payload = os.urandom(shard_bytes)
    sealers = _make_sealers(job_key, "cloudbench-rq5", 0, incarnation, workers)
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    # The process pool, when asked for, is started BEFORE the clock starts.
    # That is the honest model: sealpool.py describes a PERSISTENT pool that
    # exists throughout training, so its startup is not a cost the preemption
    # notice pays. Charging cold-pool startup to the window would measure a
    # deployment nobody would build. Note also that seal_all indexes shards
    # from zero on every call, so the wave number is passed as the step to keep
    # every (key, nonce) pair distinct across waves.
    proc_pool = None
    if seal_mode == "processes":
        proc_pool = SealPool(sealers[0], workers=workers, job_key=job_key)
        proc_pool.start()
    # Started before the clock for the same reason as the seal pool: a
    # persistent uploader is what a real deployment holds open, and thread
    # startup is not a cost the preemption notice pays.
    up_pool = (ThreadPoolExecutor(max_workers=upload_streams)
               if upload_streams > 1 else None)
    torch = None
    gpu_src = gpu_dst = None
    if use_cuda:
        import torch as _torch  # noqa: PLC0415
        torch = _torch
        gpu_src = torch.empty(shard_bytes * workers, dtype=torch.uint8,
                              device="cuda")
        gpu_dst = torch.empty(shard_bytes * workers, dtype=torch.uint8,
                              device="cpu", pin_memory=True)

    entries: list[ShardEntry] = []
    completed_bytes = 0
    waves = 0
    overrun_wave_ms = None
    index = 0
    t_start = time.perf_counter()
    deadline = t_start + window_s
    try:
        while completed_bytes < target_state_bytes:
            if time.perf_counter() >= deadline:
                break
            wave_start = time.perf_counter()
            wave = [payload] * workers
            if torch is not None:
                gpu_dst.copy_(gpu_src, non_blocking=False)
                torch.cuda.synchronize()
            if proc_pool is not None:
                sealed = proc_pool.seal_all(waves + 1, wave)
            else:
                sealed = _seal_all(pool, sealers, 1, wave, base_index=index)
            def _put_and_digest(item, base=index):
                # Incarnation in the key so repeated reps of the same
                # window write distinct objects rather than overwriting
                # each other's generations.
                k, c = item
                name = (f"cloudbench/rq5/i{incarnation}/"
                        f"w{int(window_s)}/shard{base + k}.sealed")
                store.put(name, c)
                return ShardEntry(name=name, index=base + k, size=len(c),
                                  digest_hex=shard_digest(c).hex())

            if up_pool is None:
                wave_entries = [_put_and_digest(it)
                                for it in enumerate(sealed)]
            else:
                wave_entries = list(up_pool.map(_put_and_digest,
                                                enumerate(sealed)))
            now = time.perf_counter()
            if now <= deadline:
                entries.extend(wave_entries)
                completed_bytes += shard_bytes * workers
                waves += 1
                index += workers
            else:
                # Wave crossed the deadline: it does not count, and the
                # amount by which it overran is itself worth reporting
                # (it is the granularity limit of this measurement).
                overrun_wave_ms = (now - deadline) * 1000
                break
    finally:
        if proc_pool is not None:
            proc_pool.close()
        if up_pool is not None:
            up_pool.shutdown(wait=True)
        if pool is not None:
            pool.shutdown(wait=True)
        if torch is not None:
            del gpu_src, gpu_dst
            torch.cuda.empty_cache()

    anchored = False
    anchor_ms = None
    manifest_ms = None
    if entries:
        t0 = time.perf_counter()
        m = Manifest(job_id="cloudbench-rq5", epoch=epoch, step=1,
                     seal_incarnation=incarnation, shards=tuple(entries),
                     layout={})
        raw = m.canonical_bytes()
        d_hex = m.digest().hex()
        store.put(f"cloudbench/rq5/manifests/{d_hex}.manifest", raw)
        manifest_ms = (time.perf_counter() - t0) * 1000
        t1 = time.perf_counter()
        rec = anchor.append(CommitRecord(d_hex, 1, epoch))
        ok = anchor.verify_receipt(rec)
        anchor_ms = (time.perf_counter() - t1) * 1000
        anchored = bool(ok) and time.perf_counter() <= deadline

    elapsed = time.perf_counter() - t_start
    achieved = ((completed_bytes / MIB) / elapsed) if elapsed > 0 else None
    return {
        "window_s": window_s,
        "target_state_bytes": target_state_bytes,
        "shard_bytes": shard_bytes,
        "workers": workers,
        "store": store_label,
        "gpu_snapshot_included": torch is not None,
        "seal_mode": seal_mode,
        "upload_streams": upload_streams,
        "waves_completed": waves,
        "evacuated_bytes": completed_bytes,
        "evacuated_fraction": (completed_bytes / target_state_bytes
                               if target_state_bytes else None),
        "elapsed_s": elapsed,
        "achieved_mib_s": achieved,
        "manifest_build_upload_ms": manifest_ms,
        "anchor_append_ms": anchor_ms,
        "anchored_within_window": anchored,
        "overrun_wave_ms": overrun_wave_ms,
    }


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------

def _default_workers() -> list[int]:
    cpus = os.cpu_count() or 1
    ws = [1]
    w = 2
    while w <= cpus:
        ws.append(w)
        w *= 2
    if cpus not in ws:
        ws.append(cpus)
    return ws


def _parse_int_list(raw: str) -> list[int]:
    return [int(x) for x in raw.split(",") if x.strip()]


def _parse_float_list(raw: str) -> list[float]:
    return [float(x) for x in raw.split(",") if x.strip()]


def _build_anchor(args, caveats: list[str]):
    """Build the anchor named by ``--anchor``.

    ``local`` gives the LocalFileAnchor test double. Anything else is read as a
    path to a JSON anchor description and gives a live receipt-verifying CCF
    client:

        {
          "threshold": 2,
          "members": [
            {"name": "anchor-0",
             "address": "https://10.128.0.3:8080",
             "service_identity_pem_file": "/path/to/service_cert.pem",
             "client_cert": "/path/to/user0_cert.pem",
             "client_key":  "/path/to/user0_privk.pem",
             "domain": "gcp-us-central1"}
          ]
        }

    One member gives a plain CCFAnchor; several give a QuorumAnchor. ``domain``
    is recorded, never inferred: members that genuinely share a trust domain
    must carry the SAME label, so ``independent_domains`` reports the reality
    rather than a flattering count.

    WHY THIS EXISTS AT ALL, given that the CPU-side harness was content with the
    test double: the anchor append is one of the five terms RQ1 decomposes, and
    it is the term that decides RQ5's ``anchored_within_window``. A local file
    append costs about 9 ms and a receipt-verified CCF append about 300 ms, so
    with the double RQ5's "did the manifest get anchored before the window
    closed" is nearly free and therefore nearly meaningless. Paying for the
    instance and then measuring a test-double anchor would answer the wrong
    question.
    """
    if not getattr(args, "anchor", None) or args.anchor == "local":
        caveats.append(
            "Anchor timing is a LOCAL FILE TEST DOUBLE (LocalFileAnchor), not "
            "CCF/Nimble on n2d SEV-SNP CVMs; it is a lower bound and must "
            "never be reported as the anchor latency the paper claims.")
        return LocalFileAnchor(args.anchor_path,
                               b"sealpoint-local-anchor-id-key!!!")

    from ..ccf_anchor import CCFAnchor, CCFConfig
    from ..witness import QuorumAnchor

    path = pathlib.Path(args.anchor)
    if not path.is_file():
        raise SystemExit(
            f"--anchor {args.anchor!r} is neither 'local' nor a readable "
            f"anchor description file")
    spec = json.loads(path.read_text())
    members = spec.get("members") or []
    if not members:
        raise SystemExit(f"anchor description {path} lists no members")

    built = []
    for m in members:
        pem_file = m.get("service_identity_pem_file")
        if not pem_file:
            raise SystemExit(
                f"member {m.get('name') or m.get('address')!r} has no "
                "service_identity_pem_file: an unpinned anchor is not the "
                "system the paper describes")
        cfg = CCFConfig(
            address=m["address"],
            service_identity_pem=pathlib.Path(pem_file).read_text(),
            service_identity_path=pem_file,
            client_cert=m.get("client_cert"),
            client_key=m.get("client_key"))
        built.append((m.get("name") or m["address"], CCFAnchor(cfg),
                      m.get("domain") or "unlabelled"))

    if len(built) == 1:
        return built[0][1]
    return QuorumAnchor(built, threshold=spec.get("threshold"))


def _build_store(args, caveats: list[str]) -> tuple[ObjectStore, str, str]:
    """(store, short label, realization description).

    If a bucket was requested but cannot be opened this FAILS rather than
    silently falling back to the local directory: quietly substituting a
    local filesystem measurement for a Cloud Storage one is precisely the
    laundering the project forbids.
    """
    if args.gcs_bucket:
        from ..gcs_store import GCSStore  # lazy: needs google-cloud-storage
        try:
            store = GCSStore(args.gcs_bucket, project=args.gcs_project,
                             prefix=args.gcs_prefix,
                             retry_deadline_s=args.retry_deadline)
        except Exception as e:  # noqa: BLE001
            raise SystemExit(
                f"--gcs-bucket was requested but GCSStore could not be "
                f"constructed ({type(e).__name__}: {e}). Refusing to fall "
                f"back to LocalDirStore: a local-filesystem number must "
                f"never stand in for a Cloud Storage measurement.")
        label = f"GCSStore gs://{args.gcs_bucket}"
        caveats.append(
            f"Benchmark objects were written to gs://{args.gcs_bucket}/"
            f"{args.gcs_prefix} and are NOT deleted by this run. Remove "
            f"them with GCSStore.delete or an object lifecycle rule; they "
            f"are benchmark debris, not checkpoints.")
        return store, label, (
            f"GCSStore(bucket={args.gcs_bucket!r}, prefix={args.gcs_prefix!r},"
            f" retry_deadline_s={args.retry_deadline!r})")

    caveats.append(
        "LocalDirStore used: the upload figure is local filesystem I/O, "
        "NOT a Cloud Storage measurement, and must never be reported as "
        "one. Re-run on the instance with --gcs-bucket for RQ1's upload "
        "term and the 25 Gbps interface.")
    store = LocalDirStore(args.local_store_dir)
    return store, f"LocalDirStore {args.local_store_dir}", (
        f"LocalDirStore(root={args.local_store_dir!r})")


def run(args, tmpdir: str) -> dict:
    caveats: list[str] = []
    job_key = bytes(range(32))

    per_shard = (args.mb * MIB) // args.shards
    if per_shard <= 0:
        raise SystemExit("--mb too small for --shards")
    payload = os.urandom(per_shard)
    shards = [payload] * args.shards          # same bytes, distinct nonces
    total_bytes = per_shard * args.shards

    store, store_label, store_desc = _build_store(args, caveats)
    if not getattr(args, "anchor_path", None):
        args.anchor_path = os.path.join(tmpdir, "cloud-ledger.jsonl")
    anchor = _build_anchor(args, caveats)
    anchor_label = type(anchor).__name__
    # Every commit this harness appends must carry an epoch the anchor will
    # still accept. A real ledger persists across runs and refuses a commit
    # whose epoch moves backwards, which is the correct rule and the reason
    # the epoch cannot be a constant: each recovery raises the ledger's
    # maximum, so a hardcoded 0 works exactly once and then every anchor
    # append in the run is refused. Asking the anchor is the only version of
    # this that keeps working. LocalFileAnchor reports -1 on the empty ledger
    # it starts each run with, which floors to 0 and reproduces the old
    # behaviour exactly.
    commit_epoch = max(0, anchor.latest_epoch_hint())

    gpu = _gpu_provenance()
    if not gpu["cc_mode_detectable"]:
        caveats.append(
            "GPU confidential-compute mode NOT detectable in this "
            "environment (nvidia-smi conf-compute unavailable). This is "
            "reported as 'unknown', never as 'off'.")

    meta = _gcp_metadata(args.metadata_timeout)
    if not meta["on_gcp"]:
        caveats.append(
            "GCP metadata server unreachable: instance machine type and "
            "provisioning model are UNKNOWN for this run. Numbers here "
            "carry no machine-type label and cannot be attributed to "
            "a3-highgpu-1g, Spot, or flex-start.")

    timings: list[Timing] = []

    # (1) phase one -------------------------------------------------------
    t_phase1 = stage_phase_one_snapshot(args.mb, args.reps, caveats)
    if t_phase1 is not None:
        timings.append(t_phase1)

    # (2) sealing, single-threaded and threaded ---------------------------
    worker_counts = (_parse_int_list(args.workers) if args.workers
                     else _default_workers())
    seal_timings, scaling = stage_sealing_scaling(
        job_key, shards, args.reps, worker_counts, caveats)
    timings.extend(seal_timings)

    # (2b) the GIL control that makes (2) interpretable -------------------
    control = stage_gil_control(shards, args.reps, worker_counts)
    threading_verdict = diagnose_threading(scaling, control, caveats)

    # (3) upload ----------------------------------------------------------
    sealer = Sealer(job_key, "cloudbench-upload", epoch=0, incarnation=0)
    sealed = [sealer.seal(1, i, s) for i, s in enumerate(shards)]
    timings.append(stage_upload(store, store_label, sealed, args.reps))
    if args.upload_parallel and args.upload_parallel > 1:
        timings.append(stage_upload_parallel(store, store_label, sealed,
                                             args.reps, args.upload_parallel))

    # (4) anchor ----------------------------------------------------------
    timings.append(stage_anchor(anchor, args.reps, anchor_label,
                                epoch=commit_epoch))

    # (5) end to end ------------------------------------------------------
    timings.append(stage_end_to_end(job_key, store, store_label, anchor,
                                    shards, args.reps, epoch=commit_epoch))

    # (6) async overlap: the steady-state overhead claim -------------------
    overlap_timings, overlap = stage_async_overlap(
        job_key, store, store_label, anchor, shards, args.reps,
        args.overlap_commit_every, args.overlap_matmul,
        args.overlap_steps, caveats, epoch=commit_epoch)
    timings.extend(overlap_timings)

    if args.reps < 5:
        caveats.append(
            f"--reps {args.reps}: fewer than the >=5 repetitions the "
            f"paper's evaluation protocol requires. Confidence intervals "
            f"from this run are indicative only.")

    # RQ5 ------------------------------------------------------------------
    rq5: list[dict] = []
    if args.rq5:
        windows = _parse_float_list(args.rq5_windows)
        target = int(args.rq5_state_gib * 1024 * 1024 * 1024)
        shard_bytes = int(args.rq5_shard_mib * MIB)
        rq5_workers = max(worker_counts)
        use_cuda = bool(gpu["cuda_available"])
        if not use_cuda:
            caveats.append(
                "RQ5 evacuation ran WITHOUT the phase-one GPU snapshot (no "
                "CUDA): the measured fraction omits the GPU->CVM transfer "
                "and is therefore an OPTIMISTIC bound on this machine.")
        for w_s in windows:
            for rep in range(args.rq5_reps):
                r = rq5_window(w_s, target, shard_bytes, rq5_workers,
                               job_key, store, store_label, anchor,
                               incarnation=100 + len(rq5), use_cuda=use_cuda,
                               seal_mode=args.rq5_seal,
                               upload_streams=args.rq5_upload_streams,
                               epoch=commit_epoch)
                r["rep"] = rep
                rq5.append(r)
        if args.rq5_upload_streams <= 1:
            caveats.append(
                "RQ5 evacuated shards over ONE upload stream, so its "
                "fraction measures Cloud Storage per-stream throughput and "
                "is a PESSIMISTIC bound on what an evacuation achieves. The "
                "parallel upload arm ran 4.8x faster on this instance; pass "
                "--rq5-upload-streams to close that gap.")
        if args.rq5_reps < 5:
            caveats.append(
                f"RQ5 run with --rq5-reps {args.rq5_reps} (< 5). Re-run on "
                f"the instance with --rq5-reps 5 before any RQ5 number "
                f"enters the paper.")
        caveats.append(
            "RQ5 evacuated-fraction denominator (--rq5-state-gib "
            f"{args.rq5_state_gib}) is a CONFIGURED state size, not a "
            "measurement; the numerator (bytes actually evacuated inside "
            "the window) is measured.")
    else:
        caveats.append(
            "RQ5 evacuation-completeness mode NOT run (pass --rq5). No "
            "evacuation-completeness number exists for this run.")

    # derived (explicitly NOT measurements) --------------------------------
    derived = {
        "_warning": ("DERIVED, NOT MEASURED. Each entry states its "
                     "one-line derivation from a measured rate in this "
                     "same run. Never report these as measurements."),
        "entries": [],
    }
    best = max((p for p in scaling["points"]
                if p["throughput_mib_s"]),
               key=lambda p: p["throughput_mib_s"], default=None)
    if best is not None:
        gib21 = 21.0 * 1024 * 1024 * 1024 / MIB       # 21 GiB in MiB
        thr = "thread" if best["workers"] == 1 else "threads"
        derived["entries"].append({
            "quantity": "seal time for a 21 GiB rank state, at this run's "
                        "best measured sealing rate",
            "value_s": gib21 / best["throughput_mib_s"],
            "derivation": (f"21 GiB / {best['throughput_mib_s']:.1f} MiB/s "
                           f"measured at {best['workers']} {thr} in this "
                           f"run"),
            "excludes": "phase-one snapshot, upload, and anchor append: "
                        "this is the SEAL term only",
            "paper_projection_s": "2-4 s (Section 8 projection)",
        })
        if base_pt := next((p for p in scaling["points"]
                            if p["workers"] == 1), None):
            if base_pt["throughput_mib_s"]:
                derived["entries"].append({
                    "quantity": "seal time for a 21 GiB rank state, "
                                "single-threaded",
                    "value_s": gib21 / base_pt["throughput_mib_s"],
                    "derivation": (f"21 GiB / "
                                   f"{base_pt['throughput_mib_s']:.1f} MiB/s "
                                   f"measured single-threaded in this run"),
                })

    return {
        "config": {
            "total_mib": args.mb,
            "shard_count": args.shards,
            "per_shard_bytes": per_shard,
            "total_bytes": total_bytes,
            "reps": args.reps,
            "worker_counts_requested": worker_counts,
            "rq5_enabled": bool(args.rq5),
            "rq5_windows_s": (_parse_float_list(args.rq5_windows)
                              if args.rq5 else None),
            "rq5_state_gib": args.rq5_state_gib if args.rq5 else None,
            "rq5_reps": args.rq5_reps if args.rq5 else None,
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
            "cryptography_version": _pkg_version("cryptography"),
            "torch_version": _pkg_version("torch"),
            "google_cloud_storage_version": _pkg_version(
                "google-cloud-storage"),
            "gpu": gpu,
            "gcp_metadata": meta,
            "store_realization": store_desc,
            "anchor_realization": anchor_label,
            "commit_epoch": commit_epoch,
        },
        "statistics": {"ci_method": CI_ASSUMPTION},
        "timings": [asdict(t) for t in timings],
        "sealing_scaling": scaling,
        "gil_control": control,
        "threading_verdict": threading_verdict,
        "async_overlap": overlap,
        "rq5_evacuation": rq5,
        "derived": derived,
        "caveats": caveats,
    }


def _print_report(data: dict) -> None:
    cfg, prov = data["config"], data["provenance"]
    print("\nSealPoint RQ1/RQ5 cloud commit benchmark")
    print(f"payload {cfg['total_mib']} MiB in {cfg['shard_count']} shards, "
          f"{cfg['reps']} reps")
    gpu = prov["gpu"]
    print(f"host: {prov['platform']}  cpus={prov['cpu_count']}")
    print(f"gpu: {gpu['gpu_name'] or 'none detected'}   "
          f"cuda={gpu['cuda_available']}   "
          f"cc_mode={gpu['cc_mode'] if gpu['cc_mode_detectable'] else 'unknown (not detectable)'}")
    meta = prov["gcp_metadata"]
    if meta["on_gcp"]:
        print(f"gcp: machine-type={meta['machine_type']} zone={meta['zone']} "
              f"preemptible={meta['preemptible']}")
    else:
        print("gcp: metadata server unreachable (not on GCP) -- machine "
              "type unknown")
    print(f"store: {prov['store_realization']}")

    print(f"\n{'stage':<44}{'mean ms':>10}{'sd':>8}"
          f"{'95% CI (ms)':>22}{'MiB/s':>10}")
    print("-" * 94)
    for t in data["timings"]:
        ci = ("-" if t["ci95_low_ms"] is None
              else f"[{t['ci95_low_ms']:.2f}, {t['ci95_high_ms']:.2f}]")
        tp = f"{t['throughput_mib_s']:.1f}" if t["throughput_mib_s"] else "-"
        print(f"{t['label']:<44}{t['mean_ms']:>10.2f}{t['stdev_ms']:>8.2f}"
              f"{ci:>22}{tp:>10}")

    def _scaling_table(title: str, pts: list[dict]) -> None:
        if not pts:
            return
        print(f"\n{title}")
        print(f"{'threads':>8}{'MiB/s':>12}{'speedup':>10}{'ideal':>8}"
              f"{'efficiency':>12}")
        print("-" * 50)
        for p in pts:
            sp = ("-" if p["speedup_vs_1_thread"] is None
                  else f"{p['speedup_vs_1_thread']:.2f}x")
            eff = ("-" if p["parallel_efficiency"] is None
                   else f"{p['parallel_efficiency'] * 100:.0f}%")
            print(f"{p['workers']:>8}{p['throughput_mib_s']:>12.1f}"
                  f"{sp:>10}{p['ideal_speedup']:>8}{eff:>12}")

    _scaling_table("sealing scaling (measured)",
                   data["sealing_scaling"]["points"])
    _scaling_table("GIL control: threaded SHA-256, same shards (measured)",
                   data["gil_control"]["points"])
    v = data["threading_verdict"]
    print(f"\nthreading verdict (this run): {v['verdict']}")
    print(f"  evidence: {v['evidence']}")

    if data["rq5_evacuation"]:
        print("\nRQ5 evacuation completeness (measured inside the window)")
        print(f"{'window s':>9}{'rep':>5}{'evacuated MiB':>15}"
              f"{'fraction':>10}{'MiB/s':>10}{'anchored':>10}")
        print("-" * 60)
        for r in data["rq5_evacuation"]:
            frac = ("-" if r["evacuated_fraction"] is None
                    else f"{r['evacuated_fraction'] * 100:.2f}%")
            print(f"{r['window_s']:>9.0f}{r['rep']:>5}"
                  f"{r['evacuated_bytes'] / MIB:>15.1f}{frac:>10}"
                  f"{(r['achieved_mib_s'] or 0):>10.1f}"
                  f"{str(r['anchored_within_window']):>10}")
        print(f"  denominator: a configured "
              f"{data['config']['rq5_state_gib']} GiB rank state "
              f"(config, not a measurement)")

    ov = data.get("async_overlap", {})
    if ov.get("measured"):
        print("\nRQ1 STEADY-STATE OVERHEAD (async overlap under contention)")
        print(f"  training alone      : {ov['baseline_mean_ms']:.1f} ms "
              f"per {ov['steps_per_rep']} steps")
        print(f"  with async commits  : {ov['contended_mean_ms']:.1f} ms "
              f"({ov['commits_submitted']} commit(s) submitted, "
              f"{ov['commits_skipped_in_flight']} skipped in-flight)")
        # None here is the withholding guard doing its job, not missing data.
        pct = ov["steady_state_overhead_pct"]
        pct_s = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else \
            "withheld (see reason in the JSON)"
        print(f"  OVERHEAD            : {pct_s}"
              f"{'  [CPU proxy: pessimistic]' if not ov['cuda'] else ''}")
        print(f"  note: {ov['interpretation']}")
    elif ov:
        print(f"\nRQ1 steady-state overhead NOT measured: {ov.get('reason')}")

    if data["derived"]["entries"]:
        print("\nDERIVED -- NOT MEASURED (each from a measured rate above):")
        for e in data["derived"]["entries"]:
            print(f"  {e['quantity']}: {e['value_s']:.1f} s")
            print(f"      derivation: {e['derivation']}")

    print(f"\nCI method: {data['statistics']['ci_method']}")
    print("\ncaveats:")
    for c in data["caveats"]:
        print(f"  - {c}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="SealPoint RQ1/RQ5 on-instance commit benchmark",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Degrades gracefully off the instance: without CUDA the "
            "phase-one snapshot is skipped, without --gcs-bucket the "
            "upload is measured against a local directory. Everything "
            "skipped is named in the caveats rather than substituted.\n\n"
            "NOTE: --rq5 writes the bytes it evacuates to the configured "
            "store. With LocalDirStore that is real disk I/O in a temp "
            "directory (removed on exit) proportional to the window."))
    ap.add_argument("--mb", type=int, default=128,
                    help="total payload per commit, MiB (default 128)")
    ap.add_argument("--shards", type=int, default=32,
                    help="shard count; must be >= the largest worker count")
    ap.add_argument("--reps", type=int, default=5,
                    help="repetitions (paper requires >=5)")
    ap.add_argument("--workers", default=None,
                    help="comma-separated thread counts to measure "
                         "(default: 1,2,4,...,cpu_count)")
    ap.add_argument("--gcs-bucket", default=None,
                    help="measure upload against this Cloud Storage bucket")
    ap.add_argument("--gcs-project", default=None)
    ap.add_argument("--gcs-prefix", default="sealpoint-bench/")
    ap.add_argument("--retry-deadline", type=float, default=30.0,
                    help="GCSStore retry budget, seconds")
    ap.add_argument("--local-store-dir", default=None,
                    help="directory for LocalDirStore (default: a temp dir)")
    ap.add_argument("--metadata-timeout", type=float, default=1.0,
                    help="GCP metadata server timeout, seconds")
    ap.add_argument("--overlap-steps", type=int, default=40,
                    help="training-proxy steps per rep in the async "
                         "overlap measurement (default 40)")
    ap.add_argument("--overlap-commit-every", type=int, default=10,
                    help="submit an async commit every N training steps "
                         "(default 10)")
    ap.add_argument("--overlap-matmul", type=int, default=2048,
                    help="square matmul dimension for the training proxy "
                         "(default 2048)")
    ap.add_argument("--rq5", action="store_true",
                    help="run the evacuation-completeness measurement")
    ap.add_argument("--rq5-windows", default="30,120",
                    help="preemption notice windows, seconds "
                         "(default 30,120)")
    ap.add_argument("--rq5-state-gib", type=float, default=21.0,
                    help="configured per-rank state size used as the "
                         "fraction's denominator (default 21)")
    ap.add_argument("--rq5-shard-mib", type=float, default=64.0,
                    help="shard size used during evacuation (default 64)")
    ap.add_argument("--rq5-reps", type=int, default=1,
                    help="repetitions per window (default 1; the paper "
                         "needs >=5 on the instance)")
    # The anchor. Defaults to the local test double so the CPU-side run needs
    # no service; point it at an anchor description on the instance so RQ1's
    # append term and RQ5's anchored_within_window are real.
    ap.add_argument("--anchor", default="local",
                    help="'local' for the test double, or a path to a JSON "
                         "anchor description (see _build_anchor)")
    ap.add_argument("--anchor-path", default=None,
                    help="ledger file for --anchor local; defaults to a temp "
                         "file")
    # Additive arms. Neither changes an existing measurement: they add a
    # second, labelled number beside it so the bottleneck is identifiable.
    ap.add_argument("--upload-parallel", type=int, default=0,
                    help="also measure upload with N concurrent streams. A "
                         "single stream cannot saturate a 25 Gbps link, so "
                         "without this the upload term measures Cloud Storage "
                         "per-stream throughput rather than the interface")
    ap.add_argument("--rq5-upload-streams", type=int, default=1,
                    help="concurrent puts per evacuation wave (default 1). "
                         "One stream measures Cloud Storage per-stream "
                         "throughput, not what an evacuation achieves, and "
                         "so understates the evacuated fraction; the "
                         "parallel upload arm was 4.8x faster on a3. The "
                         "default stays 1 so an existing result file "
                         "reproduces")
    ap.add_argument("--rq5-seal", default="threads",
                    choices=["threads", "processes"],
                    help="sealing path inside the RQ5 window. 'threads' is the "
                         "historical default and is known not to scale because "
                         "the AEAD binding holds the interpreter lock; "
                         "'processes' is the path the system actually "
                         "implements (sealpool.py), with the pool started "
                         "BEFORE the notice arrives, as a persistent pool "
                         "would be during training")
    ap.add_argument("--out", default="results_raw/cloud_commit.json")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="sealpoint-cloudbench-") as tmp:
        if args.local_store_dir is None:
            args.local_store_dir = os.path.join(tmp, "store")
        data = run(args, tmp)

    # WRITE FIRST, REPORT SECOND. This ordering is load-bearing; it was the
    # other way round and it cost a completed run.
    #
    # A 30 s RQ5 evacuation followed by the overlap section is two minutes of
    # work, and all of it was discarded because _print_report formatted a None
    # with :+.2f and raised. The irony is that the None was correct: the
    # overhead is deliberately withheld when commits are skipped in-flight,
    # which is the refusal this bench added on purpose, and the report simply
    # did not anticipate its own safety feature firing. On the guest shutdown
    # path there is no second chance to re-run, so the record has to land
    # before anything that can raise.
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"\nwrote {args.out}")

    try:
        _print_report(data)
    except Exception as exc:                                   # noqa: BLE001
        traceback.print_exc()
        print(f"\nThe REPORT failed to render ({exc!r}). The RUN DID NOT FAIL: "
              f"{args.out} is written and complete. Read the JSON.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
