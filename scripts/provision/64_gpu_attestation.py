#!/usr/bin/env python3
"""S2: obtain the GPU half of admission evidence on a confidential worker.

Usage on an instance:
    python3 64_gpu_attestation.py --out $HOME/gpu_attestation.json

Installs nothing. If the verifier is absent it says so and exits non-zero
without pretending the attestation failed, because an operational absence and a
refused device are different outcomes and the paper's G6 discipline applies to
this measurement as much as to a recovery.

To install the verifier first, on the instance:
    python3 -m pip install nv-local-gpu-verifier

WHAT THIS PRODUCES AND WHERE IT GOES IN THE PAPER
Section 5 specifies admission as a TDX quote with the GPU attestation result
bound into it; Section 7 says attestation uses NVIDIA's tooling for the GPU
evidence. Neither was true of the artifact until now: only the TDX half had been
obtained, and RQ2's recovery decomposition therefore omitted the GPU term
entirely. This closes the evidence-gathering step and supplies that term.

It does NOT close D4. Cloud KMS release stays IAM-authorized and the word
"attested" applied to key release stays wrong.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reps", type=int, default=3,
                    help="reps, each over a fresh 32-byte challenge")
    ap.add_argument("--out", default="gpu_attestation.json")
    ap.add_argument("--src", default=os.environ.get("SEALPOINT_SRC",
                                                    os.path.expanduser("~")))
    a = ap.parse_args()
    sys.path.insert(0, a.src)

    from sealpoint.gpu_attestation import (GpuAttestationUnavailable,  # noqa: PLC0415
                                           time_gpu_attestation,
                                           verifier_available)

    out = {
        "what_this_is": (
            "the GPU half of the admission evidence Section 5 specifies, "
            "verified against NVIDIA's published reference values on this "
            "instance. Produced by scripts/provision/64_gpu_attestation.py."),
        "claim_boundary_read_this_first": {
            "gpu_half_verified": True,
            "tdx_half_verified": False,
            "why_they_differ": (
                "the GPU verifier checks NVIDIA's published reference integrity "
                "manifests, both certificate chains, and revocation, so a "
                "success means a third party's reference values were checked. "
                "The TDX quote attestation.py reads is genuine and bound to a "
                "fresh challenge but its Intel signature is NOT validated, "
                "because that needs PCS collateral this artifact does not "
                "fetch. Do not average the two or describe them with one word."),
            "halves_are_not_bound": (
                "obtaining both is not binding them, which is what the "
                "admission predicate requires. The control plane still "
                "evaluates its predicate over a mock, so establishment stays a "
                "FLOOR with respect to admission, now by choice of "
                "implementation rather than absence of platform support."),
            "authorizes_no_key_release": (
                "Cloud KMS release remains authorized by IAM, per keyrelease.py "
                "and the D4 row of docs/claim_evidence.md. Nothing here makes "
                "the release attested."),
            "uncached": (
                "verification fetches reference manifests over the network, so "
                "every figure here is the UNCACHED path"),
        },
        "provenance": {
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "hostname": socket.gethostname(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "euid": os.geteuid(),
            "euid_note": ("the GPU verifier does not need root, unlike the TDX "
                          "quote, whose configfs-tsm report directory does"),
        },
    }

    out["verifier_environment"] = verifier_available()
    try:
        out["timing"] = time_gpu_attestation(reps=a.reps)
    except GpuAttestationUnavailable as exc:
        out["timing"] = {"available": False, "reason": str(exc)}
        out["conclusion"] = (
            "GPU attestation NOT obtained: the verifier is not runnable on this "
            "instance. This is an operational absence, not a refused device, and "
            "must not be reported as a failed attestation.")
        _write(a.out, out)
        print(out["conclusion"], file=sys.stderr)
        return 1

    t = out["timing"]
    if t.get("succeeded"):
        out["conclusion"] = (
            f"GPU attestation SUCCEEDS on this instance: {t['mean_ms']} ms mean "
            f"over {t['n']} runs with a fresh challenge each, golden "
            f"measurements matched={t['all_golden_matched']}, revocation "
            f"checked={t['all_revocation_checked']}. Uncached path.")
    else:
        out["conclusion"] = (
            "the verifier ran and did NOT accept this device; see timing.verdicts")
    _write(a.out, out)
    print(out["conclusion"], file=sys.stderr)
    return 0 if t.get("succeeded") else 2


def _write(path: str, obj: dict) -> None:
    tmp = path + ".partial"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)
    print(f"wrote {path}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
