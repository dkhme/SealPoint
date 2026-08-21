#!/usr/bin/env python3
"""Run the P5 elastic re-admission drill against the LIVE anchor and store.

`sealpoint/bench/readmission.py` is a library function with no entry point,
which is why the drill had only ever run inside the test suite against the
`LocalFileAnchor` test double and a directory store. That leaves the paper's
Section 5 claim, that a re-provisioned worker rejoins through an
attestation-gated admission recorded by a receipt-verified ledger append,
resting on a model of the ledger rather than on a ledger.

This driver supplies the three things the test double cannot:

  * a real CCF service, so the admission append is refused unless its epoch is
    the successor the service will accept, and the receipt is verified against
    a pinned service identity rather than an HMAC the harness also knows;
  * a real Cloud Storage bucket, so the sealed head being unsealed at recovery
    was really uploaded and really fetched back;
  * a real Intel TDX measurement for the joining worker, read through
    configfs-tsm, in place of the literal "att" string the tests pass.

That last one needs root, because the configfs-tsm report entry is a directory
created under a root-owned configfs. Run this with privilege, or pass
--no-attestation and accept a placeholder digest, which the output labels.

Usage on an instance:
    sudo $HOME/venv/bin/python 61_readmission_live.py \\
        --anchor $HOME/anchor.json --gcs-bucket $BUCKET \\
        --gcs-project $PROJECT --out $HOME/readmission_live.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import sys
import time


def _load(args):
    """Build the live anchor and store using the same code the benches use."""
    sys.path.insert(0, os.environ.get("SEALPOINT_SRC", os.path.expanduser("~")))
    from sealpoint.bench.cloud_commit import (_build_anchor,  # noqa: PLC0415
                                              _build_store)

    class _A:
        anchor = args.anchor
        anchor_path = None
        gcs_bucket = args.gcs_bucket
        gcs_project = args.gcs_project
        gcs_prefix = args.gcs_prefix
        retry_deadline = 30.0
        local_store_dir = args.local_store_dir

    caveats: list[str] = []
    store, label, _ = _build_store(_A(), caveats)
    anchor = _build_anchor(_A(), caveats)
    return anchor, store, label, caveats


def _attestation_digest(enabled: bool) -> tuple[str, dict]:
    """A real TDX measurement digest for the joining worker, or a placeholder.

    Never silently substitutes. The drill's security claim is about an
    attestation-gated join, so a run that could not read a measurement has to
    say so in a field a reader cannot miss.

    TIMED as of 2026-08-07 (plan 7-aug.md, item S1). The drill's report carried
    ``attestation_ms`` as null, left for the P6 build to fill and never filled.
    The stage happens here, so it is timed here.
    """
    if not enabled:
        return "att-placeholder", {
            "attestation": False,
            "reason": "--no-attestation was passed",
            "attestation_ms": None,
        }
    try:
        from sealpoint.attestation import (  # noqa: PLC0415
            admission_attestation_digest)
        challenge = os.urandom(32).hex()
        t0 = time.perf_counter()
        digest = admission_attestation_digest(challenge)
        elapsed_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:                                   # noqa: BLE001
        return "att-placeholder", {
            "attestation": False,
            "reason": f"{type(e).__name__}: {e}",
            "hint": ("the configfs-tsm report entry is a root-owned mkdir; "
                     "re-run with privilege"),
            "attestation_ms": None,
        }
    return digest, {
        "attestation": True,
        "measurement_digest_sha256": digest,
        "verified": False,
        "verification_note": ("a genuine hardware measurement, recorded but "
                              "not third-party verified"),
        "attestation_ms": round(elapsed_ms, 3),
    }


def _gpu_attestation(enabled: bool) -> dict:
    """The GPU half, verified against NVIDIA's published reference values.

    Added 2026-08-07 (item S2, composed into S1 because both stages belong to one
    admission). Section 5 specifies admission as a TDX quote with the GPU
    attestation result bound into it, and until now only the TDX half existed.

    Deliberately reported as a SEPARATE stage from the TDX one rather than folded
    into a single "attestation" number, because the two are evidence of different
    strengths: the GPU verdict is checked against a third party's published
    reference values, the TDX quote is not verified at all. Averaging them would
    describe neither. See sealpoint/gpu_attestation.py.
    """
    if not enabled:
        return {"attempted": False, "reason": "--no-gpu-attestation was passed",
                "gpu_attestation_ms": None}
    try:
        from sealpoint.gpu_attestation import (  # noqa: PLC0415
            GpuAttestationUnavailable, attest_gpu)
        try:
            r = attest_gpu(os.urandom(32))
        except GpuAttestationUnavailable as exc:
            return {"attempted": True, "available": False, "reason": str(exc),
                    "gpu_attestation_ms": None,
                    "note": ("an operational absence, NOT a refused device; do "
                             "not report this as a failed attestation")}
    except Exception as e:                                   # noqa: BLE001
        return {"attempted": True, "available": False,
                "reason": f"{type(e).__name__}: {e}",
                "gpu_attestation_ms": None}
    return {"attempted": True, "available": True,
            "succeeded": r["succeeded"],
            "third_party_verified": r["third_party_verified"],
            "golden_measurements_matched": r["golden_measurements_matched"],
            "revocation_checked": r["revocation_checked"],
            "uncached": True,
            "gpu_attestation_ms": r["elapsed_ms"]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--anchor", default="local")
    ap.add_argument("--gcs-bucket")
    ap.add_argument("--gcs-project")
    ap.add_argument("--gcs-prefix", default="readmit/")
    ap.add_argument("--local-store-dir", default="/tmp/sealpoint-readmit")
    ap.add_argument("--job-id", default="sealpoint-readmit-live")
    ap.add_argument("--shards-per-rank", type=int, default=8)
    ap.add_argument("--shard-kib", type=int, default=256)
    ap.add_argument("--evicted", default="w0")
    ap.add_argument("--replacement", default=None,
                    help="name of the joining worker (default: this host)")
    ap.add_argument("--no-attestation", action="store_true")
    ap.add_argument("--no-gpu-attestation", action="store_true",
                    help="skip the GPU half; the TDX half is separate")
    ap.add_argument("--out", default="readmission_live.json")
    args = ap.parse_args()

    anchor, store, store_label, caveats = _load(args)
    from sealpoint.bench.readmission import readmission_drill  # noqa: PLC0415
    from sealpoint.keyrelease import bench_job_key             # noqa: PLC0415

    host = socket.gethostname().split(".")[0]
    replacement = args.replacement or host
    digest, att = _attestation_digest(not args.no_attestation)
    gpu_att = _gpu_attestation(not args.no_gpu_attestation)

    before = (args.evicted, "w1")
    after = (replacement + "-new", "w1")

    # Timed as of 2026-08-07 (item S1). The report's key_release_ms was null.
    # This driver uses the deterministic bench stand-in, so what the timing
    # measures is the stand-in and not a release; the label says so in the
    # output rather than leaving a bare number to be misread as a KMS figure.
    t_key = time.perf_counter()
    job_key = bench_job_key(args.job_id)
    key_release_ms = (time.perf_counter() - t_key) * 1000

    t0 = time.perf_counter()
    report = readmission_drill(
        job_key, args.job_id, anchor, store,
        membership_before=before,
        membership_after=after,
        attest_after=(digest, digest),
        shards_per_rank=args.shards_per_rank,
        shard_bytes=args.shard_kib * 1024)
    wall_ms = (time.perf_counter() - t0) * 1000

    # Fill the two stages the drill left as null. readmission_drill's own comment
    # says they are "stages the attestation/KMS build (P6) will fill in; not
    # faked here", and they were never filled. They are measured in this driver
    # because this is where those stages actually execute.
    report["attestation_ms"] = att.get("attestation_ms")
    report["gpu_attestation_ms"] = gpu_att.get("gpu_attestation_ms")
    report["key_release_ms"] = round(key_release_ms, 4)
    report["key_release_source"] = "bench"
    report["key_release_note"] = (
        "the deterministic bench stand-in, NOT a Cloud KMS release and NOT a "
        "security mechanism. The timing is the stand-in's. A real release is "
        "measured separately at about 0.3 s cold and 0.11 s warm; see the D4 row "
        "of docs/claim_evidence.md, and note that release is authorized by IAM "
        "rather than by attestation.")

    if not att.get("attestation"):
        caveats.append(
            "The joining worker's attestation digest is a PLACEHOLDER, not a "
            f"hardware measurement ({att.get('reason')}). The drill still "
            "exercises the admission append, the receipt verification, the "
            "epoch successor rule and cross-incarnation key isolation, but it "
            "does not show an attestation-gated join.")
    caveats.append(
        "Membership is a tuple of NAMES; the drill replaces one worker and "
        "checks that the admission opens a strictly greater epoch, that the "
        "incarnation equals the admission receipt's ledger index, and that a "
        "new-incarnation key cannot unseal a prior-incarnation shard. It does "
        "not itself prove those names correspond to distinct trust domains; "
        "the two-instance run's gates do that.")

    out = {
        "drill": report,
        "wall_ms": wall_ms,
        "anchor_realization": type(getattr(anchor, "inner", anchor)).__name__,
        "store": store_label,
        "joining_worker": {"hostname": host, "membership_name": after[0],
                           **att},
        # Kept as its own block, never merged into joining_worker's TDX fields.
        # The two halves are evidence of different strengths and one word must
        # not cover both: the GPU verdict is checked against NVIDIA's published
        # reference values, the TDX measurement is not verified at all.
        "gpu_attestation": gpu_att,
        "evidence_halves_are_not_bound": (
            "obtaining both halves is not binding them, which is what the "
            "admission predicate of Section 5 requires. The control plane still "
            "evaluates its predicate over a mock, so establishment remains a "
            "floor with respect to admission."),
        "job_id": args.job_id,
        "provenance": {
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                          time.gmtime()),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "euid": os.geteuid(),
        },
        "caveats": caveats,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)

    print(json.dumps({k: v for k, v in out.items()
                      if k not in ("drill", "caveats")}, indent=2))
    print("\n--- drill ---")
    print(json.dumps(report, indent=2)[:2000])
    print("\ncaveats:")
    for c in caveats:
        print("  -", c)
    print(f"\nwrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
