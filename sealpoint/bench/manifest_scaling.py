"""RQ3 manifest-verification scaling, plus the 4d manifest-granularity
ablation.

`commit_cost.py` measures the Merkle root and the manifest build at ONE
fixed shard count, which supports "the shard-content digests, not the
tree, dominate" at that one point and nothing more. Section 8's RQ3
promises a curve from 10^2 to 10^4 shards and a per-tensor versus
per-shard granularity ablation; neither existed. This harness is that
measurement.

What it measures, swept over shard count N
------------------------------------------
  (a) merkle root        r over N shard digests h_i.
  (b) commit side        Manifest construction + canonical_bytes + H(M).
  (c) recovery side      Manifest.from_canonical_bytes: parse, recompute
                         the root, fail closed on mismatch. This is the
                         cost recovery actually pays, and it is the one
                         RQ3 is really about.
  (d) manifest size      len(canonical_bytes()) as a function of N, so
                         Section 4's "32 bytes per shard digest, plus
                         constants that do not grow with model size" is
                         CHECKED rather than asserted. The measured
                         bytes-per-shard slope is reported next to 32.
  (e) shard digests      SHA-256 over N shards of REAL bytes, so the
                         dominance claim is a measured ratio at every N
                         rather than a one-point observation.

Plus the 4d ablation: the same quantities at two or three granularities
(many small shards versus few large ones) for a CONSTANT total payload.
Holding the payload constant is what makes the comparison fair -- it is
the same model state either way, so every difference between the rows is
attributable to granularity and to nothing else.

Discipline (inherited from commit_cost.py and cloud_commit.py)
--------------------------------------------------------------
Every number printed was measured in the run that printed it. Nothing is
projected, defaulted, or carried over from a previous run. Anything this
environment could not do is named in `caveats` rather than substituted.

Run:
    python -m sealpoint.bench.manifest_scaling --reps 5

Output: a readable table plus results_raw/manifest_scaling.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass

from .. import __version__
from ..manifest import Manifest, ShardEntry, merkle_root, shard_digest
from ..pipeline import _shard_object_name

MIB = 1024 * 1024

# Section 4 ("The Manifest and the Commit Point") says the manifest is
# "32 bytes per shard digest, plus constants that do not grow with model
# size". 32 is the raw SHA-256 digest length; this benchmark measures what
# the canonical serialization actually costs per shard and prints both.
PAPER_CLAIMED_BYTES_PER_SHARD = 32


# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------

# Two-sided 95% critical values of Student's t by degrees of freedom. Used
# instead of 1.96 because the paper's >=5 reps means n is small and sigma
# is estimated from the sample, not known. Values are the standard table
# (mathematical constants, not measurements); df > 30 falls back to the
# normal limit. Same table and same reasoning as cloud_commit.py.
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

FIT_ASSUMPTION = (
    "bytes-per-shard slope = ordinary least squares fit of measured "
    "len(canonical_bytes()) against shard count over the sweep points. "
    "The fit is reported with its R^2 because the true relation is only "
    "piecewise linear: the shard index and the size field gain a decimal "
    "digit as N grows, so the marginal cost per shard is a step function, "
    "not a constant. Per-interval marginal slopes are reported alongside."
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


def _linfit(xs: list[float], ys: list[float]) -> dict | None:
    """Ordinary least squares y = slope*x + intercept, with R^2."""
    n = len(xs)
    if n < 2:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    return {
        "slope_bytes_per_shard": slope,
        "intercept_bytes": intercept,
        "r_squared": (1.0 - ss_res / ss_tot) if ss_tot > 0 else None,
        "points": n,
    }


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


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------
#
# Two separate fixtures, deliberately.
#
# The tree/manifest measurements (a)-(d) need N DISTINCT 32-byte digests
# and nothing else: a Merkle root does not care where its leaves came
# from, so generating N megabyte shards to obtain them would burn memory
# and time without changing a single measured quantity.
#
# The content-digest measurement (e) is the opposite: it must hash real
# bytes or it measures nothing. It therefore allocates a pool of DISTINCT
# random buffers and hashes `shard_bytes` of real data N times. Where the
# pool cap forces the pool to be smaller than N the buffers cycle, which
# is recorded per point and named in the caveats, because a cycling pool
# sits warmer in cache than a genuinely distinct N-shard state would.

def _digest_set(n: int) -> list[bytes]:
    """N distinct 32-byte digests (deterministic, so N is reproducible)."""
    return [hashlib.sha256(i.to_bytes(8, "big")).digest() for i in range(n)]


def _entries(digests: list[bytes], job_id: str, incarnation: int, step: int,
             ciphertext_size: int) -> tuple[ShardEntry, ...]:
    """Manifest entries using the DEPLOYMENT object-key scheme.

    Names come from pipeline._shard_object_name, not from a short toy
    label, because the name is a per-shard field of the canonical
    serialization and a toy name would understate the measured
    bytes-per-shard slope.
    """
    return tuple(
        ShardEntry(name=_shard_object_name(job_id, incarnation, step, i),
                   index=i, size=ciphertext_size, digest_hex=d.hex())
        for i, d in enumerate(digests))


def _content_pool(n: int, shard_bytes: int,
                  cap_bytes: int) -> tuple[list[bytes], int]:
    """N shard buffers of real random bytes, from a capped distinct pool.

    Returns (list of N buffer references, number of DISTINCT buffers).
    """
    if shard_bytes <= 0:
        raise SystemExit("shard size must be positive")
    distinct = max(1, min(n, cap_bytes // shard_bytes))
    bufs = [os.urandom(shard_bytes) for _ in range(distinct)]
    return [bufs[i % distinct] for i in range(n)], distinct


# ---------------------------------------------------------------------------
# one sweep point
# ---------------------------------------------------------------------------

def measure_point(n: int, shard_bytes: int, reps: int, cap_bytes: int,
                  job_id: str, timings: list[Timing], caveats: list[str],
                  tag: str = "sweep") -> dict:
    """Measure (a)-(e) at shard count N. Every field is measured here.

    `tag` distinguishes the RQ3 sweep rows from the 4d ablation rows in the
    stage table, since the two use the same shard counts at different shard
    sizes and would otherwise be indistinguishable.
    """
    digests = _digest_set(n)
    ciphertext_size = shard_bytes + 16          # AEAD tag; nonce is derived
    entries = _entries(digests, job_id, 0, 1000, ciphertext_size)

    # --- (a) Merkle root over N digests --------------------------------
    merkle_root(digests)                                        # warm
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        merkle_root(digests)
        samples.append((time.perf_counter() - t0) * 1000)
    t_merkle = _stats(f"[{tag}] N={n} merkle root", samples,
                      note="leaves SHA256(0x00||h_i), nodes "
                           "SHA256(0x01||l||r), odd node promoted")
    timings.append(t_merkle)

    # --- (b) commit side: build + canonical_bytes + H(M) ----------------
    # NOTE: canonical_bytes() calls root_hex(), so this stage CONTAINS a
    # full Merkle root plus the hex->bytes conversion of all N digests.
    # It is not additive with (a); (a) is the isolated tree term.
    def build() -> tuple[Manifest, bytes, bytes]:
        m = Manifest(job_id=job_id, epoch=0, step=1000, seal_incarnation=0,
                     shards=entries, layout={})
        raw = m.canonical_bytes()
        return m, raw, hashlib.sha256(raw).digest()

    build()                                                     # warm
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        build()
        samples.append((time.perf_counter() - t0) * 1000)
    t_build = _stats(f"[{tag}] N={n} manifest build+serialize+H(M)", samples,
                     note="includes a full merkle root: canonical_bytes() "
                          "calls root_hex()")
    timings.append(t_build)

    _, raw, hm = build()

    # --- (c) recovery side: parse + internal-consistency check ----------
    # from_canonical_bytes recomputes the root from the parsed shard list
    # and raises if it disagrees with the recorded one. That fail-closed
    # recomputation is the cost recovery actually pays.
    parsed = Manifest.from_canonical_bytes(raw)                 # warm
    if parsed.root_hex() != json.loads(raw.decode())["merkle_root"]:
        raise RuntimeError("benchmark fixture is internally inconsistent")
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        Manifest.from_canonical_bytes(raw)
        samples.append((time.perf_counter() - t0) * 1000)
    t_parse = _stats(f"[{tag}] N={n} manifest parse + root check", samples,
                     note="from_canonical_bytes: json parse, rebuild "
                          "entries, recompute root, fail closed on mismatch")
    timings.append(t_parse)

    # --- (e) shard-content digests over REAL bytes ----------------------
    content, distinct = _content_pool(n, shard_bytes, cap_bytes)
    content_bytes = n * shard_bytes
    [shard_digest(c) for c in content]                          # warm
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        [shard_digest(c) for c in content]
        samples.append((time.perf_counter() - t0) * 1000)
    t_digest = _stats(f"[{tag}] N={n} shard digests, real bytes", samples,
                      content_bytes,
                      note=f"{distinct} distinct buffers of {shard_bytes} B"
                           + ("" if distinct >= n else
                              f", cycled to reach N={n}"))
    timings.append(t_digest)
    if distinct < n:
        caveats.append(
            f"[{tag}] N={n}: the shard-content pool held {distinct} distinct "
            f"{shard_bytes}-byte buffers ({distinct * shard_bytes / MIB:.1f} "
            f"MiB) and cycled them to reach N. Real bytes are hashed either "
            f"way, but a cycling pool stays warmer in cache than a genuinely "
            f"distinct N-shard state, so the digest term -- and therefore "
            f"the digest/tree dominance ratio -- is if anything OPTIMISTIC "
            f"for the digest side at this N. Raise --pool-cap-mib to remove "
            f"the cycling.")

    # --- (d) manifest size ---------------------------------------------
    manifest_bytes = len(raw)

    tree_total = (t_build.mean_ms + t_parse.mean_ms)
    return {
        "shard_count": n,
        "shard_bytes": shard_bytes,
        "content_bytes_hashed": content_bytes,
        "distinct_content_buffers": distinct,
        "content_pool_cycled": distinct < n,
        "merkle_root_ms": t_merkle.mean_ms,
        "manifest_build_hm_ms": t_build.mean_ms,
        "manifest_parse_check_ms": t_parse.mean_ms,
        "shard_digest_ms": t_digest.mean_ms,
        "shard_digest_mib_s": t_digest.throughput_mib_s,
        "manifest_bytes": manifest_bytes,
        "manifest_bytes_per_shard_gross": manifest_bytes / n,
        "raw_digest_bytes": 32 * n,
        "manifest_bytes_over_raw_digest_bytes": manifest_bytes / (32 * n),
        "manifest_bytes_over_content_bytes": manifest_bytes / content_bytes,
        "manifest_digest_hex": hm.hex(),
        "ratio_digest_over_merkle": (t_digest.mean_ms / t_merkle.mean_ms
                                     if t_merkle.mean_ms > 0 else None),
        "ratio_digest_over_build_plus_parse": (t_digest.mean_ms / tree_total
                                               if tree_total > 0 else None),
        "ratio_digest_over_parse": (t_digest.mean_ms / t_parse.mean_ms
                                    if t_parse.mean_ms > 0 else None),
    }


# ---------------------------------------------------------------------------
# 4d: manifest-granularity ablation
# ---------------------------------------------------------------------------

def _lcm_list(values: list[int]) -> int:
    out = 1
    for v in values:
        out = out * v // math.gcd(out, v)
        if out > 1 << 40:                      # runaway; caller falls back
            return out
    return out


def granularity_ablation(counts: list[int], payload_bytes: int, reps: int,
                         cap_bytes: int, job_id: str,
                         timings: list[Timing],
                         caveats: list[str]) -> dict:
    """Same measurements at 2-3 granularities for a CONSTANT total payload.

    Fairness is the whole point: it is the same model state in every row,
    so any difference between rows is attributable to granularity alone.
    The payload is first rounded down to a common multiple of the shard
    counts so that shard_bytes * N is EXACTLY equal across rows rather
    than approximately equal.
    """
    lcm = _lcm_list(sorted(set(counts)))
    aligned = payload_bytes
    exact = False
    if 0 < lcm <= payload_bytes:
        aligned = (payload_bytes // lcm) * lcm
        exact = aligned > 0
    if not exact:
        caveats.append(
            f"Granularity ablation: the requested shard counts "
            f"{sorted(set(counts))} have no common multiple at or below the "
            f"{payload_bytes} B payload, so per-row totals differ by the "
            f"integer-division remainder. The comparison is then only "
            f"approximately payload-matched; the exact per-row totals are "
            f"recorded in the JSON.")
        aligned = payload_bytes

    rows = []
    for n in sorted(set(counts)):
        shard_bytes = aligned // n
        if shard_bytes <= 0:
            caveats.append(
                f"Granularity ablation: N={n} skipped, the payload leaves "
                f"less than one byte per shard.")
            continue
        pt = measure_point(n, shard_bytes, reps, max(cap_bytes, aligned),
                           job_id, timings, caveats, tag="4d")
        pt["ablation_row"] = True
        pt["actual_payload_bytes"] = shard_bytes * n
        pt["commit_side_ms"] = (pt["shard_digest_ms"]
                                + pt["manifest_build_hm_ms"])
        pt["recovery_side_ms"] = (pt["shard_digest_ms"]
                                  + pt["manifest_parse_check_ms"])
        pt["manifest_bytes_pct_of_payload"] = (
            100.0 * pt["manifest_bytes"] / pt["actual_payload_bytes"])
        rows.append(pt)

    # Finest versus coarsest, computed from the measurements just taken.
    # Ratios of measured quantities, not projections.
    comparison = None
    if len(rows) >= 2:
        coarse, fine = rows[0], rows[-1]
        comparison = {
            "coarsest_shards": coarse["shard_count"],
            "finest_shards": fine["shard_count"],
            "granularity_factor": fine["shard_count"] / coarse["shard_count"],
            "manifest_bytes_growth": (fine["manifest_bytes"]
                                      / coarse["manifest_bytes"]),
            "shard_digest_growth": (fine["shard_digest_ms"]
                                    / coarse["shard_digest_ms"]
                                    if coarse["shard_digest_ms"] > 0 else None),
            "commit_side_growth": (fine["commit_side_ms"]
                                   / coarse["commit_side_ms"]
                                   if coarse["commit_side_ms"] > 0 else None),
            "recovery_side_growth": (fine["recovery_side_ms"]
                                     / coarse["recovery_side_ms"]
                                     if coarse["recovery_side_ms"] > 0
                                     else None),
            "note": "the payload is identical in both rows, so these growth "
                    "factors are the price of granularity alone; the shard "
                    "digest term grows even though the same number of bytes "
                    "is hashed, because per-call overhead is paid once per "
                    "shard",
        }

    totals = {r["actual_payload_bytes"] for r in rows}
    return {
        "comparison_finest_vs_coarsest": comparison,
        "what": "identical measurements at 2-3 shard granularities for a "
                "constant total payload (per-tensor-like many-small-shards "
                "versus per-shard-like few-large-shards)",
        "why_fair": "the total payload is held constant across rows -- the "
                    "same model state either way -- so every difference "
                    "between rows is attributable to granularity and to "
                    "nothing else",
        "requested_payload_bytes": payload_bytes,
        "aligned_payload_bytes": aligned,
        "payload_exactly_matched_across_rows": len(totals) == 1,
        "per_row_payload_bytes": sorted(totals),
        "rows": rows,
    }


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------
# instance-hosted term: fetching the manifest from the object store
# ---------------------------------------------------------------------------

def _build_fetch_store(args, caveats: list[str]):
    """The store the fetch term measures against, or (None, None) to skip it.

    Refuses to silently substitute a local directory for Cloud Storage, for
    the same reason cloud_commit refuses it: a local-filesystem GET reported
    as an object-store latency is not a weaker measurement, it is a wrong one.
    """
    if not getattr(args, "gcs_bucket", None):
        return None, None
    from ..gcs_store import GCSStore                            # noqa: PLC0415
    try:
        store = GCSStore(args.gcs_bucket, project=args.gcs_project,
                         prefix=args.gcs_prefix)
    except Exception as e:                                      # noqa: BLE001
        raise SystemExit(
            f"--gcs-bucket was requested but GCSStore could not be built "
            f"({type(e).__name__}: {e}). Refusing to fall back to a local "
            f"directory: RQ3's fetch term is a Cloud Storage measurement or "
            f"it is nothing.")
    caveats.append(
        f"Manifest objects were written to gs://{args.gcs_bucket}/"
        f"{args.gcs_prefix} and are NOT deleted by this run.")
    return store, f"GCSStore gs://{args.gcs_bucket}"


def _trust_domain_provenance() -> dict:
    """Ask the hardware whether this run is inside a trust domain.

    RQ3's standing caveat used to assert unconditionally that these are
    commodity-hardware numbers and that nothing here had been measured inside
    a TD. Once the bench started running on the confidential instance that
    assertion became false, and a caveat that is false is worse than no
    caveat: a reader who checks one and finds it wrong stops trusting the
    others.

    The check is a real TDX quote read rather than a command-line flag,
    because a flag records what the operator believed and a quote records
    what the silicon reports. The measurement is NOT verified against Intel
    collateral here, so it establishes only that a trust domain answered.

    The answer is a TRI-STATE, for the same reason `gcs_store` separates a
    404 from a timeout and `keyrelease` separates a refusal from a transport
    failure. Reading a quote through configfs-tsm means creating a directory
    under a root-owned configfs, so an unprivileged process gets EACCES on a
    machine that is a perfectly good trust domain. Reporting that as "not a
    trust domain" would label a confidential run as commodity hardware, which
    is the exact mislabelling this function was added to prevent. Absence of
    permission is not absence of a trust domain, so it reports `None` and
    says what it would take to decide.
    """
    try:
        from ..attestation import admission_attestation_digest  # noqa: PLC0415
        digest = admission_attestation_digest("00" * 32)
    except PermissionError as e:
        return {"in_trust_domain": None,
                "undetermined": True,
                "reason": f"PermissionError: {e}",
                "how_to_decide": ("the configfs-tsm report entry is a mkdir "
                                  "in a root-owned directory; re-run this "
                                  "bench with privilege to decide")}
    except Exception as e:                                      # noqa: BLE001
        # An AttestationUnavailable carrying EACCES is the same situation
        # arriving wrapped, since attestation.py maps operational failures
        # onto its own type.
        text = str(e)
        if "Permission denied" in text or "Errno 13" in text:
            return {"in_trust_domain": None,
                    "undetermined": True,
                    "reason": f"{type(e).__name__}: {e}",
                    "how_to_decide": ("the configfs-tsm report entry is a "
                                      "mkdir in a root-owned directory; "
                                      "re-run with privilege to decide")}
        return {"in_trust_domain": False,
                "undetermined": False,
                "reason": f"{type(e).__name__}: {e}"}
    return {
        "in_trust_domain": True,
        "undetermined": False,
        "measurement_digest_sha256": digest,
        "verified": False,
        "verification_note": ("a genuine hardware measurement, recorded but "
                              "not third-party verified"),
    }


def manifest_fetch(store, store_label: str, counts: list[int],
                   reps: int, ciphertext_size: int,
                   caveats: list[str]) -> list[dict]:
    """Fetch a manifest from the object store and verify it, per shard count.

    The sweep above measures manifest work on bytes already in memory. A
    recovering group does not have those bytes; it has an object name and a
    digest proven by the anchor. So the term a recovery actually pays first is
    this one: GET the manifest, parse it, and check that what came back
    canonicalizes to the digest the anchor proved. Only then can shard fetches
    begin.

    The digest check is the reason this is a security measurement and not just
    a download: a manifest fetched from an untrusted store is a claim until it
    matches the anchored digest, so the parse and the re-derivation are on the
    critical path by construction and are timed together with the GET.
    """
    out = []
    for n in counts:
        entries = _entries(_digest_set(n), "rq3-fetch", 0, 1, ciphertext_size)
        m = Manifest(job_id="rq3-fetch", epoch=0, step=1, seal_incarnation=0,
                     shards=entries, layout={})
        raw = m.canonical_bytes()
        want = m.digest().hex()
        name = f"rq3/manifests/n{n}/{want}.manifest"
        store.put(name, raw)

        samples, verified = [], 0
        for _ in range(reps):
            t0 = time.perf_counter()
            got = store.get(name)
            parsed = Manifest.from_canonical_bytes(got)
            ok = parsed.digest().hex() == want
            samples.append((time.perf_counter() - t0) * 1000)
            verified += int(ok)
        if verified != reps:
            raise SystemExit(
                f"manifest fetched from {store_label} failed its digest "
                f"check at n={n} ({verified}/{reps} verified). A fetch "
                f"benchmark that reports a latency for bytes it could not "
                f"verify is measuring the wrong thing.")
        out.append({
            "shards": n,
            "manifest_bytes": len(raw),
            "fetch_parse_verify_ms": statistics.fmean(samples),
            "sd_ms": (statistics.stdev(samples) if len(samples) > 1 else 0.0),
            "reps": reps,
            "all_verified": True,
            "store": store_label,
        })
    caveats.append(
        f"Manifest-fetch term measured against {store_label}. It is one "
        f"round trip per rep with no concurrency, which is what a recovering "
        f"rank does: it needs THE manifest before it can fetch anything else, "
        f"so there is nothing to overlap it with.")
    return out


# ---------------------------------------------------------------------------

def _parse_int_list(raw: str) -> list[int]:
    return [int(x) for x in raw.split(",") if x.strip()]


def run(args) -> dict:
    caveats: list[str] = []
    timings: list[Timing] = []
    job_id = "manifest-scaling-bench"

    counts = sorted(set(_parse_int_list(args.shards)))
    if not counts:
        raise SystemExit("--shards produced no shard counts")
    shard_bytes = int(args.shard_kib * 1024)
    cap_bytes = int(args.pool_cap_mib * MIB)

    sweep = [measure_point(n, shard_bytes, args.reps, cap_bytes, job_id,
                           timings, caveats)
             for n in counts]

    # --- (d) size scaling: measured slope versus the paper's 32 --------
    fit = _linfit([float(p["shard_count"]) for p in sweep],
                  [float(p["manifest_bytes"]) for p in sweep])
    marginals = []
    for a, b in zip(sweep, sweep[1:]):
        dn = b["shard_count"] - a["shard_count"]
        if dn > 0:
            marginals.append({
                "from_shards": a["shard_count"],
                "to_shards": b["shard_count"],
                "marginal_bytes_per_shard":
                    (b["manifest_bytes"] - a["manifest_bytes"]) / dn,
            })
    size_scaling = {
        "assumption": FIT_ASSUMPTION,
        "fit": fit,
        "marginal_between_points": marginals,
        "paper_claim_bytes_per_shard": PAPER_CLAIMED_BYTES_PER_SHARD,
        "paper_claim_source": "sections/04_design_pipeline.tex: \"the "
                              "manifest is small: 32 bytes per shard "
                              "digest, plus constants that do not grow "
                              "with model size\"",
        "measured_over_claimed": (
            fit["slope_bytes_per_shard"] / PAPER_CLAIMED_BYTES_PER_SHARD
            if fit else None),
        "object_key_scheme": _shard_object_name(job_id, 0, 1000, 0),
    }
    if fit and fit["slope_bytes_per_shard"] > PAPER_CLAIMED_BYTES_PER_SHARD:
        caveats.append(
            f"MEASURED SIZE DISCREPANCY: the canonical manifest costs "
            f"{fit['slope_bytes_per_shard']:.1f} bytes per shard in this "
            f"run, {fit['slope_bytes_per_shard'] / PAPER_CLAIMED_BYTES_PER_SHARD:.1f}x "
            f"Section 4's \"32 bytes per shard digest\". 32 is the raw "
            f"SHA-256 length; the serialization additionally carries the "
            f"digest in HEX (64 B) plus the object key, index, size and "
            f"JSON punctuation. The claim is true of the digest and false "
            f"of the manifest, and the slope depends on the object-key "
            f"scheme, which is a deployment choice: "
            f"{size_scaling['object_key_scheme']!r} here.")

    # --- (e) dominance, at every N -------------------------------------
    dominance = {
        "claim": "the shard-content digests, not the tree, dominate "
                 "(Section 8 RQ3)",
        "measured_at_shard_bytes": shard_bytes,
        "points": [{
            "shard_count": p["shard_count"],
            "shard_digest_ms": p["shard_digest_ms"],
            "merkle_root_ms": p["merkle_root_ms"],
            "manifest_build_hm_ms": p["manifest_build_hm_ms"],
            "manifest_parse_check_ms": p["manifest_parse_check_ms"],
            "ratio_digest_over_merkle": p["ratio_digest_over_merkle"],
            "ratio_digest_over_build_plus_parse":
                p["ratio_digest_over_build_plus_parse"],
        } for p in sweep],
    }
    over_tree = [p["ratio_digest_over_merkle"] for p in sweep
                 if p["ratio_digest_over_merkle"] is not None]
    over_all = [p["ratio_digest_over_build_plus_parse"] for p in sweep
                if p["ratio_digest_over_build_plus_parse"] is not None]
    dominance["holds_vs_merkle_at_every_N"] = bool(
        over_tree) and all(r > 1.0 for r in over_tree)
    dominance["holds_vs_manifest_work_at_every_N"] = bool(
        over_all) and all(r > 1.0 for r in over_all)
    dominance["min_ratio_digest_over_merkle"] = min(over_tree, default=None)
    dominance["min_ratio_digest_over_build_plus_parse"] = min(over_all,
                                                              default=None)
    if over_all and not dominance["holds_vs_manifest_work_at_every_N"]:
        bad = [p["shard_count"] for p in sweep
               if (p["ratio_digest_over_build_plus_parse"] or 0) <= 1.0]
        caveats.append(
            f"MEASURED: at {shard_bytes} B per shard the content digests do "
            f"NOT dominate the manifest work at shard counts {bad}. The "
            f"dominance claim is a statement about the shard SIZE, not the "
            f"shard count; it is reported here with the size it was "
            f"measured at.")
    if over_tree and not dominance["holds_vs_merkle_at_every_N"]:
        caveats.append(
            "MEASURED: the content digests did not exceed the bare Merkle "
            "root cost at every shard count in this sweep. See the "
            "dominance table.")

    # --- 4d ablation ----------------------------------------------------
    ablation = granularity_ablation(
        _parse_int_list(args.ablation_shards),
        int(args.ablation_payload_mib * MIB), args.reps, cap_bytes, job_id,
        timings, caveats)

    # --- the two instance-hosted terms -----------------------------------
    td = _trust_domain_provenance()
    fetch: list[dict] = []
    store, store_label = _build_fetch_store(args, caveats)
    if store is not None:
        fetch = manifest_fetch(store, store_label,
                               _parse_int_list(args.shards), args.reps,
                               shard_bytes + 16, caveats)

    # --- standing caveats ------------------------------------------------
    if td.get("in_trust_domain"):
        caveats.append(
            "Verification ran INSIDE an Intel TDX trust domain: a quote read "
            "through configfs-tsm succeeded and its measurement digest is in "
            "provenance. The digest is recorded but not third-party verified, "
            "and it identifies a software stack rather than this run.")
    elif td.get("undetermined"):
        caveats.append(
            "Whether this run was inside a trust domain is UNDETERMINED: the "
            "quote read needs privilege and did not get it, so these numbers "
            "must not be described as trust-domain numbers OR as commodity "
            "numbers on this evidence alone. Check the host in provenance and "
            f"re-run with privilege to decide. ({td.get('reason')})")
    else:
        caveats.append(
            "These are CPU-side costs on commodity hardware, NOT the "
            "confidential a3-highgpu-1g trust domain. Intel TDX imposes "
            "memory encryption and a different cache/memory-bandwidth "
            "regime; no number in this run may be reported as an on-instance "
            f"RQ3 result. ({td.get('reason')})")
    if not fetch:
        caveats.append(
            "Manifest UPLOAD and DOWNLOAD are NOT measured: this run never "
            "touched an object store. RQ3's recovery-side cost in deployment "
            "is this parse-and-check term plus a Cloud Storage GET of the "
            "manifest bytes, and the GET is not here. Pass --gcs-bucket on "
            "the instance to measure it.")
    caveats.append(
        "The anchor append and receipt verification are NOT measured here "
        "(commit_cost.py measures them against LocalFileAnchor, a test "
        "double). RQ3 is the manifest term only.")
    caveats.append(
        "Sealing is NOT measured here: the shard-digest term hashes "
        "plaintext-sized buffers of random bytes, not real AEAD "
        "ciphertext. SHA-256 cost depends on length, not on content, so "
        "this is the right cost for a ciphertext of the same length, but "
        "the AEAD itself is commit_cost.py's term, not this one.")
    caveats.append(
        "The tree and manifest terms are measured over N distinct 32-byte "
        "digests generated directly, NOT over digests of the hashed "
        "buffers. A Merkle root's cost does not depend on where its leaves "
        "came from, and generating 10^4 distinct large shards to obtain "
        "them would change no measured quantity; the content-digest term "
        "(e) is where real bytes are hashed.")
    caveats.append(
        "Per-tensor granularity is modelled as 'many small shards' by "
        "shard COUNT and SIZE only. The artifact has no per-tensor manifest "
        "mode -- ShardEntry carries no tensor identity -- so this ablation "
        "measures the cost consequence of granularity, not a second "
        "manifest schema. A real per-tensor manifest would carry tensor "
        "names and shapes and would therefore be LARGER per entry than the "
        "rows measured here.")
    caveats.append(
        "Timed regions exclude one warm-up call per stage, so the figures "
        "are warm-cache, warm-interpreter costs; a first-ever call in a "
        "freshly started recovery process would be slower.")
    caveats.append(
        "Size figures are DETERMINISTIC -- len(canonical_bytes()) is a "
        "function of the shard count and the object-key scheme, so the "
        "bytes-per-shard slope reproduces byte-for-byte across runs. The "
        "TIMINGS do not: on commodity hardware they move by roughly 10% "
        "run to run (docs/claim_evidence.md open item 8 records the same "
        "instability for the SIV/GCM ratio). Quote a range or re-run; never "
        "quote one local run as a stable figure.")
    smallest = min((t.mean_ms for t in timings), default=None)
    if smallest is not None and smallest < 0.1:
        caveats.append(
            f"The smallest stage measured here is {smallest:.3f} ms. Ratios "
            f"whose denominator is a sub-0.1 ms stage (the Merkle root at "
            f"the low end of the sweep) are dominated by scheduler noise "
            f"and swing widely between runs; the ratios against the larger "
            f"build+H(M) and parse+check stages are the stable ones.")
    if args.reps < 5:
        caveats.append(
            f"--reps {args.reps}: fewer than the >=5 repetitions the "
            f"paper's evaluation protocol requires. Confidence intervals "
            f"from this run are indicative only.")
    if max(counts) < 10000:
        caveats.append(
            f"Sweep stopped at N={max(counts)}: Section 8's RQ3 promises "
            f"10^2 to 10^4, so this run does not cover the stated range.")

    return {
        "config": {
            "shard_counts": counts,
            "shard_bytes": shard_bytes,
            "shard_kib": args.shard_kib,
            "reps": args.reps,
            "content_pool_cap_bytes": cap_bytes,
            "ablation_shard_counts": sorted(set(
                _parse_int_list(args.ablation_shards))),
            "ablation_payload_mib": args.ablation_payload_mib,
            "entry_size_field": "ciphertext size = shard bytes + 16 B AEAD "
                                "tag (the nonce is derived, not stored)",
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
            "trust_domain": td,
        },
        "statistics": {"ci_method": CI_ASSUMPTION,
                       "fit_method": FIT_ASSUMPTION},
        "timings": [asdict(t) for t in timings],
        "sweep": sweep,
        "size_scaling": size_scaling,
        "dominance": dominance,
        "granularity_ablation": ablation,
        "manifest_fetch": fetch,
        "caveats": caveats,
    }


def _print_report(data: dict) -> None:
    cfg, prov = data["config"], data["provenance"]
    print("\nSealPoint RQ3 manifest-verification scaling "
          "(+ 4d granularity ablation)")
    print(f"shard counts {cfg['shard_counts']} at {cfg['shard_bytes']} B "
          f"per shard, {cfg['reps']} reps")
    print(f"host: {prov['platform']}  cpus={prov['cpu_count']}  "
          f"python {prov['python']}")

    print(f"\n{'stage':<48}{'mean ms':>10}{'sd':>8}"
          f"{'95% CI (ms)':>22}{'MiB/s':>10}")
    print("-" * 98)
    for t in data["timings"]:
        ci = ("-" if t["ci95_low_ms"] is None
              else f"[{t['ci95_low_ms']:.3f}, {t['ci95_high_ms']:.3f}]")
        tp = f"{t['throughput_mib_s']:.1f}" if t["throughput_mib_s"] else "-"
        print(f"{t['label']:<48}{t['mean_ms']:>10.3f}{t['stdev_ms']:>8.3f}"
              f"{ci:>22}{tp:>10}")

    print("\n(d) manifest size versus shard count (measured)")
    print(f"{'shards':>8}{'manifest B':>13}{'B/shard':>10}"
          f"{'marginal B/shard':>18}{'x raw 32B':>11}{'% of payload':>14}")
    print("-" * 74)
    marg = {m["to_shards"]: m["marginal_bytes_per_shard"]
            for m in data["size_scaling"]["marginal_between_points"]}
    for p in data["sweep"]:
        mm = marg.get(p["shard_count"])
        mms = "-" if mm is None else f"{mm:.2f}"
        print(f"{p['shard_count']:>8}{p['manifest_bytes']:>13}"
              f"{p['manifest_bytes_per_shard_gross']:>10.2f}{mms:>18}"
              f"{p['manifest_bytes_over_raw_digest_bytes']:>11.2f}"
              f"{100 * p['manifest_bytes_over_content_bytes']:>14.4f}")
    fit = data["size_scaling"]["fit"]
    if fit:
        print(f"\n  measured slope: {fit['slope_bytes_per_shard']:.2f} "
              f"bytes/shard  (intercept {fit['intercept_bytes']:.1f} B, "
              f"R^2 {fit['r_squared']:.6f})")
        print(f"  paper claims:   "
              f"{data['size_scaling']['paper_claim_bytes_per_shard']} "
              f"bytes/shard plus constants  -> measured is "
              f"{data['size_scaling']['measured_over_claimed']:.2f}x the "
              f"claim")
        print(f"  object-key scheme in force: "
              f"{data['size_scaling']['object_key_scheme']}")

    print("\n(e) do the shard-content digests dominate the tree? (measured "
          f"at {data['dominance']['measured_at_shard_bytes']} B per shard)")
    print(f"{'shards':>8}{'digest ms':>12}{'merkle ms':>12}"
          f"{'build+H ms':>12}{'parse ms':>11}{'dig/merkle':>12}"
          f"{'dig/(b+p)':>12}")
    print("-" * 79)
    for p in data["dominance"]["points"]:
        r1 = ("-" if p["ratio_digest_over_merkle"] is None
              else f"{p['ratio_digest_over_merkle']:.2f}x")
        r2 = ("-" if p["ratio_digest_over_build_plus_parse"] is None
              else f"{p['ratio_digest_over_build_plus_parse']:.2f}x")
        print(f"{p['shard_count']:>8}{p['shard_digest_ms']:>12.3f}"
              f"{p['merkle_root_ms']:>12.3f}"
              f"{p['manifest_build_hm_ms']:>12.3f}"
              f"{p['manifest_parse_check_ms']:>11.3f}{r1:>12}{r2:>12}")
    d = data["dominance"]

    def _minr(key: str) -> str:
        v = d[key]
        return "-" if v is None else f"{v:.2f}x"

    print(f"  vs the bare Merkle root: holds at every N = "
          f"{d['holds_vs_merkle_at_every_N']} "
          f"(min {_minr('min_ratio_digest_over_merkle')})")
    print(f"  vs build+H(M) plus parse+check: holds at every N = "
          f"{d['holds_vs_manifest_work_at_every_N']} "
          f"(min {_minr('min_ratio_digest_over_build_plus_parse')})")

    ab = data["granularity_ablation"]
    print("\n4d ablation: manifest granularity at CONSTANT total payload")
    print(f"  payload held at {ab['aligned_payload_bytes']} B "
          f"({ab['aligned_payload_bytes'] / MIB:.2f} MiB) in every row, "
          f"exactly matched = {ab['payload_exactly_matched_across_rows']}.")
    print(f"  {ab['why_fair']}.")
    print(f"\n{'shards':>8}{'shard B':>10}{'digest ms':>11}{'merkle ms':>11}"
          f"{'build+H ms':>12}{'parse ms':>10}{'manifest B':>12}"
          f"{'% payload':>11}{'commit ms':>11}{'recover ms':>12}")
    print("-" * 108)
    for r in ab["rows"]:
        print(f"{r['shard_count']:>8}{r['shard_bytes']:>10}"
              f"{r['shard_digest_ms']:>11.3f}{r['merkle_root_ms']:>11.3f}"
              f"{r['manifest_build_hm_ms']:>12.3f}"
              f"{r['manifest_parse_check_ms']:>10.3f}"
              f"{r['manifest_bytes']:>12}"
              f"{r['manifest_bytes_pct_of_payload']:>11.4f}"
              f"{r['commit_side_ms']:>11.3f}{r['recovery_side_ms']:>12.3f}")
    print("  commit ms = shard digests + manifest build/serialize/H(M); "
          "recover ms = shard digests + manifest parse/root-check.")
    cmp_ = ab.get("comparison_finest_vs_coarsest")
    if cmp_:
        def _g(v):
            return "-" if v is None else f"{v:.2f}x"
        print(f"  {cmp_['granularity_factor']:.0f}x finer "
              f"({cmp_['coarsest_shards']} -> {cmp_['finest_shards']} shards, "
              f"same bytes): manifest {_g(cmp_['manifest_bytes_growth'])}, "
              f"shard digests {_g(cmp_['shard_digest_growth'])}, "
              f"commit side {_g(cmp_['commit_side_growth'])}, "
              f"recovery side {_g(cmp_['recovery_side_growth'])}.")

    print(f"\nCI method: {data['statistics']['ci_method']}")
    print(f"fit method: {data['statistics']['fit_method']}")
    print("\ncaveats:")
    for c in data["caveats"]:
        print(f"  - {c}")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="SealPoint RQ3 manifest-verification scaling benchmark",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Memory discipline: the tree and manifest terms need only N "
            "distinct 32-byte digests, so the sweep does not allocate N "
            "large shards to reach 10^4. The content-digest term hashes "
            "real bytes from a pool capped by --pool-cap-mib; when the cap "
            "forces the pool below N the buffers cycle and the run says so "
            "in its caveats."))
    ap.add_argument("--shards", default="100,300,1000,3000,10000",
                    help="comma-separated shard counts to sweep "
                         "(default spans 10^2 to 10^4)")
    ap.add_argument("--shard-kib", type=float, default=16.0,
                    help="shard size for the content-digest term, KiB "
                         "(default 16)")
    ap.add_argument("--reps", type=int, default=5,
                    help="repetitions (paper requires >=5)")
    ap.add_argument("--pool-cap-mib", type=float, default=192.0,
                    help="cap on the distinct shard-content pool, MiB "
                         "(default 192, which is enough for the default "
                         "sweep to hash 10^4 DISTINCT 16 KiB shards without "
                         "cycling; lower it to trade fidelity for RAM)")
    ap.add_argument("--ablation-shards", default="100,1000,10000",
                    help="shard counts for the 4d granularity ablation")
    ap.add_argument("--ablation-payload-mib", type=float, default=64.0,
                    help="total payload held CONSTANT across ablation rows, "
                         "MiB (default 64)")
    # RQ3's second instance-hosted term. Without a bucket the fetch term is
    # skipped and said to be skipped, never approximated locally.
    ap.add_argument("--gcs-bucket",
                    help="measure the manifest fetch term against this "
                         "Cloud Storage bucket (RQ3's recovery-side GET)")
    ap.add_argument("--gcs-project")
    ap.add_argument("--gcs-prefix", default="rq3/")
    ap.add_argument("--out", default="results_raw/manifest_scaling.json")
    args = ap.parse_args()

    data = run(args)
    _print_report(data)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
