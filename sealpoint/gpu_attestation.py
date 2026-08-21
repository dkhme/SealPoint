"""GPU attestation for a confidential worker, the half ``attestation.py`` does not cover.

WHY THIS IS A SEPARATE MODULE
-----------------------------
``attestation.py`` reads an Intel TDX quote and is scrupulous that what it
produces is "a genuine hardware measurement, recorded but not third-party
verified", because verifying a TDX quote needs Intel PCS collateral this
artifact does not fetch.

The GPU half is the OPPOSITE case, and putting it in that module would blur the
boundary that module exists to police. NVIDIA's local GPU verifier does verify:
it fetches the device's attestation report, authenticates the driver and VBIOS
reference integrity manifests, checks both certificate chains and their
revocation status, and compares runtime measurements against the golden values
published for the device. When it succeeds, a third party's published reference
values have been checked.

So this artifact holds evidence of two different strengths, and the paper should
say so rather than average them:

    Intel TDX quote      genuine, bound to a fresh challenge, NOT verified
    GPU attestation      verified against NVIDIA's published reference values

WHAT SECTION 5 AND SECTION 7 CLAIMED BEFORE THIS EXISTED
--------------------------------------------------------
Section 5 specifies admission as a joining worker presenting "a valid TDX quote
with the GPU attestation result bound into it", and Section 7 states that
"Attestation uses nvtrust and the NVIDIA remote attestation service for the GPU
evidence". Neither was true of the artifact: a grep for nvtrust, nvidia, or
gpu_attestation across ``attestation.py`` returned nothing, and only the TDX half
had ever been obtained. This module closes that gap for the evidence-gathering
step, and only that step.

THE THREE THINGS THAT COST AN EARLIER ATTEMPT ON THE SIBLING PROJECT
--------------------------------------------------------------------
Recorded because each one produced a confident wrong answer, and each would
produce the same wrong answer again:

1.  The evidence does NOT come from ``nvidia-smi``. That tool exposes
    confidential-compute STATE, which is a different thing, and an earlier probe
    concluded the GPU half was unavailable on this platform after looking only
    there. The supported path is NVIDIA's attestation SDK and local GPU verifier,
    both installed from PyPI.
2.  The flag is ``--allow_hold_cert``, with underscores. The hyphenated spelling
    is rejected. It tolerates a certificate in the OCSP "hold" state, which is
    common on fresh instances and is not a verification failure.
3.  The verifier prints "GPU Attestation is Successful." A success check that
    looks for "attestation successful" as a contiguous string reports a passing
    run as a failure.

WHAT THIS STILL DOES NOT DO
---------------------------
It does not BIND the GPU verdict to the TDX quote, which is what the admission
predicate of Section 5 requires. Obtaining both halves is not binding them. Our
control plane still evaluates its predicate over a mock, so the establishment
figures stay a floor with respect to admission. What changes is that the floor is
now a floor by choice of implementation rather than by absence of platform
support, and the cost of the missing step is bounded by the measurements here.

It also does not release a key against the verdict. Cloud KMS release remains
authorized by IAM, for the platform reasons ``keyrelease.py`` documents, and
nothing here alters the D4 claim boundary. The word "attested" applied to key
release stays wrong.

ONE COST PROPERTY THAT MATTERS FOR RQ2
-------------------------------------
Verification is not purely local. It retrieves publicly published reference
manifests over the network, so the figure this module reports is the UNCACHED
path. A deployment may cache the manifests and pay less. Report it as uncached.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import time

# Substring the local verifier prints on success. Matched case-insensitively.
# See point 3 of the module docstring: a contiguous "attestation successful"
# never appears, so matching that reports a pass as a failure.
_SUCCESS_TOKENS = ("attestation is successful", "verified successfully")
_GOLDEN_TOKEN = "matching with the golden measurements"
_REVOCATION_TOKEN = "revocation status verification successful"

# Which interpreter runs the verifier. Overridable, and the reason is a real
# dependency conflict rather than a preference: installing
# ``nv-local-gpu-verifier`` downgrades ``cryptography`` below what the ``ccf``
# package requires, so on a worker that must do BOTH receipt verification and
# GPU attestation the verifier lives in its own virtual environment. Without
# this override the re-admission drill, which runs in the bench environment,
# would report the GPU stage as unavailable and record a null for its duration,
# which is precisely the defect plan item S1 exists to remove.
#
# Default is unchanged, so nothing that worked before behaves differently.
_PY = os.environ.get("SEALPOINT_VERIFIER_PYTHON", "python3")


class GpuAttestationUnavailable(RuntimeError):
    """The verifier is not installed, or no CC-capable GPU is present.

    Distinguished from a verification FAILURE on purpose, and for the same reason
    ``anchor.py`` separates ``KeyReleaseRefused`` from ``KeyReleaseUnavailable``:
    an operational absence must never be recorded as a refusal, or as a pass.
    """


class GpuAttestationFailed(RuntimeError):
    """The verifier ran and did not accept the device."""


def _sh(cmd: list[str], timeout: int = 240) -> dict:
    """Run a command, capture everything, never raise on a non-zero exit."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return {"argv": cmd, "rc": p.returncode,
                "stdout": p.stdout[-4000:], "stderr": p.stderr[-4000:]}
    except FileNotFoundError as exc:
        return {"argv": cmd, "rc": None, "error": f"not found: {exc}"}
    except subprocess.TimeoutExpired:
        return {"argv": cmd, "rc": None, "error": f"timed out after {timeout}s"}


def verifier_available() -> dict:
    """Is NVIDIA's local GPU verifier installed and runnable?

    Probed rather than assumed, and reported as a structure rather than a bool,
    so a run that could not attest says which of the several preconditions was
    missing instead of leaving a reader to guess.
    """
    out = {
        "python": _sh([_PY, "-c", "import sys; print(sys.version)"], 30),
        "sdk_importable": _sh(
            [_PY, "-c",
             "import nv_attestation_sdk; print(nv_attestation_sdk.__file__)"], 60),
        "local_verifier_importable": _sh(
            [_PY, "-c", "import verifier; print(verifier.__file__)"], 60),
        "nvidia_smi_present": shutil.which("nvidia-smi") is not None,
    }
    help_run = _sh([_PY, "-m", "verifier.cc_admin", "--help"], 120)
    out["cc_admin_help"] = help_run
    text = (help_run.get("stdout") or "") + (help_run.get("stderr") or "")
    out["cc_admin_available"] = "usage" in text.lower()
    # Recorded and kept SEPARATE from the verdict. State is not evidence.
    if out["nvidia_smi_present"]:
        out["cc_state_not_evidence"] = _sh(
            ["nvidia-smi", "conf-compute", "-f"], 30)
        out["cc_ready_state_not_evidence"] = _sh(
            ["nvidia-smi", "conf-compute", "-grs"], 30)
    return out


def attest_gpu(challenge: bytes) -> dict:
    """Verify this GPU against NVIDIA's published reference values, once.

    ``challenge`` is a caller-supplied nonce, passed to the verifier as hex, so
    the verdict is over evidence this call chose rather than over a cached
    report. That is the same discipline ``attestation.read_tdx_quote`` applies to
    ``REPORTDATA``, and for the same reason: an unbound verdict could be a replay.

    Returns a structure. Raises ``GpuAttestationUnavailable`` if the verifier is
    not present, because that is not a failed attestation and must not be
    recorded as one.
    """
    if len(challenge) < 16:
        raise ValueError("challenge must be at least 16 bytes")
    avail = verifier_available()
    if not avail["cc_admin_available"]:
        raise GpuAttestationUnavailable(
            "NVIDIA local GPU verifier (verifier.cc_admin) is not runnable here. "
            "It installs from PyPI (nv-local-gpu-verifier). Note that nvidia-smi "
            "exposes confidential-compute state and NOT attestation evidence, so "
            "its presence says nothing about whether this will work.")

    t0 = time.perf_counter()
    run = _sh([_PY, "-m", "verifier.cc_admin",
               "--allow_hold_cert", "--nonce", challenge.hex()], 300)
    elapsed_ms = (time.perf_counter() - t0) * 1e3

    text = ((run.get("stdout") or "") + (run.get("stderr") or "")).lower()
    succeeded = (run.get("rc") == 0
                 and any(t in text for t in _SUCCESS_TOKENS))
    return {
        "succeeded": succeeded,
        "elapsed_ms": round(elapsed_ms, 1),
        "challenge_hex_prefix": challenge.hex()[:16],
        "challenge_bytes": len(challenge),
        "golden_measurements_matched": _GOLDEN_TOKEN in text,
        "revocation_checked": _REVOCATION_TOKEN in text,
        "rc": run.get("rc"),
        "verdict_tail": ((run.get("stdout") or "")
                         + (run.get("stderr") or ""))[-1500:],
        "uncached": True,
        "uncached_note": ("verification fetches published reference integrity "
                          "manifests over the network, so this is the UNCACHED "
                          "path and a caching deployment pays less"),
        "third_party_verified": succeeded,
        "claim_boundary": (
            "verified against NVIDIA's published reference values. This is "
            "STRONGER evidence than the TDX quote attestation.py records, which "
            "is genuine but unverified. It is NOT a binding of the two halves, "
            "and it authorizes no key release: Cloud KMS release remains "
            "IAM-authorized, per keyrelease.py."),
    }


def time_gpu_attestation(reps: int = 3) -> dict:
    """Cost of the GPU half, each rep over a fresh challenge.

    Three reps by default rather than five: each run fetches reference manifests
    over the network and takes on the order of a second and a half, and the
    quantity is a platform cost rather than one of our own that replication would
    sharpen. The observed range is reported instead of a confidence interval, for
    the reason Section 8 gives about small sample counts.
    """
    samples, verdicts = [], []
    for _ in range(reps):
        r = attest_gpu(os.urandom(32))
        verdicts.append(r)
        if r["succeeded"]:
            samples.append(r["elapsed_ms"])
    if not samples:
        return {"available": True, "succeeded": False, "n": 0,
                "reason": "the verifier ran but accepted the device in no rep",
                "verdicts": verdicts}
    m = statistics.fmean(samples)
    return {
        "available": True,
        "succeeded": True,
        "n": len(samples),
        "mean_ms": round(m, 1),
        "stdev_ms": round(statistics.stdev(samples), 1) if len(samples) > 1 else 0.0,
        "min_ms": round(min(samples), 1),
        "max_ms": round(max(samples), 1),
        "all_golden_matched": all(v["golden_measurements_matched"] for v in verdicts),
        "all_revocation_checked": all(v["revocation_checked"] for v in verdicts),
        "uncached": True,
        "verdicts": verdicts,
    }
