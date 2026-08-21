#!/usr/bin/env python3
"""Generate K_J and wrap it once per job id, INSIDE the confidential VM.

Run this on a TDX worker whose service account holds
``roles/cloudkms.cryptoKeyEncrypter`` on the job KEK. Used for S1b on
2026-08-08.

WHY THIS EXISTS AND WHY IT RUNS ON THE WORKER. K_J's plaintext must not travel.
The earlier wrap was performed from a workstation, which put the plaintext on a
machine outside the trust boundary the paper argues about, and left the resulting
ciphertext bound to a single job id nobody wrote down. Here the key is generated
in this process's memory inside the trust domain, wrapped through Cloud KMS, and
dropped. It is never written to disk, never printed, and never leaves the VM.
Only the ciphertexts and sha256(K_J) are written out, and ``keyrelease.py`` says
in its own docstring that a KMS ciphertext is not secret and may sit in an
adversary-controlled bucket.

WHY ONE CIPHERTEXT PER JOB ID. ``KeyReleaseConfig.effective_aad`` defaults to the
job id, so the wrap is bound to it as additional authenticated data and a
ciphertext issued for one job cannot be replayed into another. That is a property
worth having, and it is why five replicate episodes need five wraps rather than
one shared file. Sharing one file across five job ids fails with Cloud KMS
"Decryption failed / INVALID_ARGUMENT", which is the binding working and not a
misconfiguration.

Usage:
    69_wrap_job_key_in_vm.py JOB_ID [JOB_ID ...]

Writes, in $HOME:
    kj_<suffix>.wrapped   one per job id, where suffix is the last dash-segment
    kj.sha256             the pinned digest, for --job-key-digest

The digest matters: ``release_job_key`` checks it, which distinguishes a wrong
ciphertext from a corrupted response without needing a CRC32C round trip.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sys

KEY = ("projects/PROJECT_ID/locations/us-central1/keyRings/"
       "sealpoint-p6/cryptoKeys/job-kek")


def main() -> int:
    jobs = sys.argv[1:]
    if not jobs:
        print(__doc__)
        return 2
    from google.cloud import kms  # noqa: PLC0415 -- worker-only dependency

    home = os.path.expanduser("~")
    digest_path = os.path.join(home, "kj.sha256")
    if os.path.exists(digest_path):
        print(f"REFUSING to overwrite {digest_path}. A second key would make "
              "every ciphertext already on disk undecryptable, and the failure "
              "would appear later as an authenticated-decryption error on a "
              "shard rather than here.")
        return 1

    k = secrets.token_bytes(32)
    digest = hashlib.sha256(k).hexdigest()
    client = kms.KeyManagementServiceClient()
    for job in jobs:
        resp = client.encrypt(request={"name": KEY, "plaintext": k,
                                       "additional_authenticated_data":
                                           job.encode("utf-8")})
        suffix = job.rsplit("-", 1)[-1]
        out = os.path.join(home, f"kj_{suffix}.wrapped")
        with open(out, "wb") as fh:
            fh.write(resp.ciphertext)
        print(f"wrapped for {job}: {len(resp.ciphertext)} bytes -> "
              f"{os.path.basename(out)}")
    with open(digest_path, "w") as fh:
        fh.write(digest)
    del k
    print("digest written; the plaintext never left this process")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
