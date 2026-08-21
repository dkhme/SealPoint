#!/usr/bin/env python3
"""SealPoint testbed, step 42: run the P6 key release ON a confidential VM.

Runs the real ``sealpoint.keyrelease`` and ``sealpoint.attestation`` modules,
not a re-implementation, so what this records is what a deployment would do.
It produces one JSON record per invocation covering three things:

1.  The Cloud KMS release of K_J, with the principal, the elapsed
    milliseconds, and whether the released material matched the pinned
    sha256(K_J). Never the key itself.
2.  The Intel TDX hardware measurement, bound to this run's challenge, and
    the digest that goes into ``AdmissionRecord.attestation_digests``.
3.  The resulting admission record, built with the real dataclass, which is
    the artifact ``recovery.recover`` would append to the anchor.

``--expect`` makes the outcome self-checking, which is what a negative control
needs: ``--expect refused`` exits 0 only if the release was actually refused,
so "the control passed" cannot be a misread of a crash or a typo in a key
name. Either way the record is written, because a refusal is the observable
being measured and has to be recorded as carefully as a success.

The attestation half needs root to write configfs, and it degrades honestly:
on a machine with no TDX it records ``available: false`` with the reason and
carries on with the key release, rather than pretending a measurement exists.

Run on the instance, with the sealpoint package on the path:

    sudo python3 52_p6_release.py \
        --kms-key projects/P/locations/us-central1/keyRings/R/cryptoKeys/K \
        --wrapped-key kj.wrapped --job-id sealpoint-p6 \
        --pin "$(cat kj.sha256)" --out record.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import socket
import sys
import time
import urllib.request

from sealpoint.anchor import AdmissionRecord
from sealpoint.attestation import (AttestationMalformed, AttestationUnavailable,
                                   admission_attestation_digest,
                                   read_measurement)
from sealpoint.keyrelease import (KeyReleaseConfig, KeyReleaseRefused,
                                  KeyReleaseUnavailable, release_job_key)

_MD = "http://metadata.google.internal/computeMetadata/v1/instance/"


def metadata(path: str) -> str | None:
    """One instance metadata field, or None off Google Cloud."""
    try:
        req = urllib.request.Request(_MD + path,
                                     headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=2.0) as r:
            return r.read().decode().strip()
    except Exception:  # noqa: BLE001 -- absence is not an error
        return None


def measure(challenge_hex: str) -> dict:
    """The hardware measurement half, recorded honestly either way."""
    started = time.perf_counter()
    try:
        digest = admission_attestation_digest(challenge_hex)
        # Read once more for the full register set, which is what makes the
        # digest checkable by a reader rather than an opaque number. The
        # second read uses the same challenge, so it must echo it too.
        nonce = hashlib.sha512(challenge_hex.encode()).digest()
        m = read_measurement(nonce)
        rec = m.provenance()
        rec["available"] = True
        rec["digest_matches_second_read"] = (digest == m.digest_hex())
    except (AttestationUnavailable, AttestationMalformed) as e:
        rec = {"available": False,
               "error_class": type(e).__name__,
               "error": str(e),
               "measurement_digest": None}
    rec["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description="P6 key release on an instance")
    ap.add_argument("--kms-key", required=True)
    ap.add_argument("--wrapped-key", required=True)
    ap.add_argument("--job-id", default="sealpoint-p6")
    ap.add_argument("--pin", default=None,
                    help="pinned sha256(K_J) hex; released material that does "
                         "not match is refused")
    ap.add_argument("--epoch", type=int, default=1,
                    help="the NEW epoch this admission would open")
    ap.add_argument("--challenge", default=None,
                    help="freshness challenge hex; a fresh one is drawn if "
                         "omitted, which is what recovery.recover does")
    ap.add_argument("--expect", choices=["released", "refused"],
                    default="released")
    ap.add_argument("--reps", type=int, default=1,
                    help="repeat the release to get a latency distribution")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    challenge = args.challenge or secrets.token_hex(32)
    cfg = KeyReleaseConfig(source="kms", job_id=args.job_id,
                           kms_key=args.kms_key,
                           wrapped_key_path=args.wrapped_key,
                           expected_key_digest_hex=args.pin)

    attempts, released_digest, outcome = [], None, "released"
    for _ in range(max(1, args.reps)):
        prov: dict = {}
        try:
            key = release_job_key(cfg, provenance=prov)
            # The only value derived from K_J that may be recorded. It lets a
            # reader confirm both instances got the SAME key without the key
            # appearing anywhere.
            released_digest = hashlib.sha256(key).hexdigest()
            del key
        except KeyReleaseRefused:
            outcome = "refused"
        except KeyReleaseUnavailable:
            # Not a refusal. Reported as its own outcome so a network failure
            # can never be counted as a policy holding.
            outcome = "unavailable"
        attempts.append(prov)
        if outcome != "released":
            break

    record = {
        "hostname": socket.gethostname(),
        "instance_name": metadata("name"),
        "instance_id": metadata("id"),
        "zone": (metadata("zone") or "").split("/")[-1] or None,
        "service_account": metadata("service-accounts/default/email"),
        "job_id": args.job_id,
        "challenge": challenge,
        "outcome": outcome,
        "expected_outcome": args.expect,
        "released_key_digest": released_digest,
        "pinned_key_digest": args.pin,
        "key_digest_matches_pin": (args.pin is not None
                                   and released_digest == args.pin.lower()),
        "key_release_attempts": attempts,
        "key_release_ms": [a.get("elapsed_ms") for a in attempts],
        "attestation": measure(challenge),
    }

    if outcome == "released" and record["attestation"]["available"]:
        adm = AdmissionRecord(
            job_id=args.job_id,
            membership=(record["instance_name"] or record["hostname"],),
            attestation_digests=(record["attestation"]["measurement_digest"],),
            epoch=args.epoch, challenge=challenge)
        record["admission_record"] = adm.to_obj()

    text = json.dumps(record, indent=2)
    print(text)
    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")

    if outcome != args.expect:
        print(f"MISMATCH: outcome {outcome!r}, expected {args.expect!r}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
