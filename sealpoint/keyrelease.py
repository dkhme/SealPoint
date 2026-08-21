"""Release of the job data-encryption key K_J from Cloud KMS (P6).

WHAT K_J IS AND WHY ITS RELEASE IS A SEPARATE MODULE
----------------------------------------------------
Every sealing key in the system is derived from K_J:
``crypto.derive_incarnation_key`` computes K_iota = HKDF(K_J, J || e || iota)
and a ``Sealer`` holds only the derived key. So K_J is the single secret
whose custody decides whether a worker can read a job's shards at all. In
the protocol (paper Section 5) the release of K_J is the gate a worker
passes on the way into a membership, and it sits between receipt
verification and key derivation in ``recovery.recover``. This module is
that gate.

THE HONEST SHAPE OF WHAT IS BUILT HERE (OPTION C)
-------------------------------------------------
The design in ``docs/build_task_p1_p6.md`` conditions the release on a
hardware attestation: a Workload Identity Pool provider trusts the
confidential instance's attestation token, keyed on the image measurement,
so only the measured worker image can assume the principal that KMS will
answer. That design is NOT what this module implements, and the reason is a
platform limit rather than a shortcut. On Google Cloud, a bare confidential
VM cannot obtain a token such a pool will accept: the token-issuing agent
ships only in the Confidential Space image, Google Cloud Attestation covers
AMD SEV rather than the TDX platform the workers use, and MRTD and RTMR are
not exposed as token claims, so there would be nothing to key the attribute
mapping on. Adopting Confidential Space would turn the worker into a
container and change the run recipe. The supervisor descoped the step
(2026-07-30, recorded in ``docs/HANDOFF_p6.md``).

So, plainly: **the principal here is an ordinary Google Cloud service
account, and the release is authorized by IAM, not by attestation.** What
is real is the custody boundary and its failure mode: K_J never exists in
the repo, it exists only as ciphertext until a principal Cloud KMS accepts
unwraps it, the unwrap is bound to a job by additional authenticated data,
and every path that does not produce exactly the right 32 bytes raises
instead of returning key material. What is absent is the binding from that
principal to measured code. Any claim of the form "K_J is released only to
an attested domain" is not supported by this module. See
``docs/gcp_p1_p6_report.md`` for the resulting claim adjustments.

TWO FAILURE CLASSES, KEPT APART ON PURPOSE
------------------------------------------
This module copies the discipline ``gcs_store.py`` documents for the object
store, because the same confusion would corrupt the same results:

*  ``KeyReleaseRefused`` means the platform said no, or the material that
   came back was not the key. It is a security-relevant event and, in a
   negative control, the outcome being measured.
*  ``KeyReleaseUnavailable`` means the transport failed. A timeout is an
   operational fact about a network, not evidence that a policy held.

Collapsing the second into the first would let flaky networking be counted
as a successful refusal, which is the most flattering possible bug for a
paper whose central claim is a refusal. Both fail closed: neither returns
bytes.

NOTHING HERE LOGS KEY MATERIAL
------------------------------
No exception message, provenance record, or return value in this module
carries K_J, the ciphertext's plaintext, or any prefix of either. The one
value derived from K_J that may be recorded is
``sha256(K_J)``, which is used as an integrity pin and is written only when
the caller already supplied it.
"""

from __future__ import annotations

import base64
import hashlib
import pathlib
import time
from dataclasses import dataclass

KEY_BYTES = 32                  # K_J is a 32-byte AES-256 key (crypto.py)
_KMS_ENDPOINT = "https://cloudkms.googleapis.com/v1"
_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_METADATA_EMAIL = ("http://metadata.google.internal/computeMetadata/v1/"
                   "instance/service-accounts/default/email")

# HTTP statuses that mean "the platform refused this principal" rather than
# "the request did not get through". 400 is included because Cloud KMS
# answers a wrong additional-authenticated-data value with INVALID_ARGUMENT,
# which is a refusal of this ciphertext for this job.
_REFUSAL_STATUSES = frozenset({400, 401, 403, 404, 412})


class KeyReleaseRefused(Exception):
    """K_J was not released, and the reason is a policy or integrity check.

    Covers an IAM denial, a wrong additional-authenticated-data value, a
    missing or malformed wrapped key, and released material that fails the
    length or digest check.
    """


class KeyReleaseUnavailable(RuntimeError):
    """K_J was not released because the transport failed.

    Deliberately not a ``KeyReleaseRefused``: see the module docstring. The
    originating exception is preserved as ``__cause__``.
    """


def bench_job_key(job_id: str) -> bytes:
    """Deterministic 32-byte stand-in so every rank derives the same key.

    NOT a security mechanism and not a key release: it exists so the local
    test suite and the single-host smoke run work with no cloud project.
    This is the canonical definition; ``bench/distributed_commit`` defers to
    it so that a run recorded before this module existed and a ``--key-source
    bench`` run today produce byte-identical keys and remain comparable.
    """
    return hashlib.sha256(("sealpoint-bench-job-key:" + job_id)
                          .encode()).digest()


@dataclass(frozen=True)
class KeyReleaseConfig:
    """Everything needed to obtain K_J, and nothing secret.

    ``source`` selects the realization: ``kms`` performs a real Cloud KMS
    unwrap, ``bench`` returns the deterministic stand-in above.

    ``kms_key`` is the full resource name,
    ``projects/P/locations/L/keyRings/R/cryptoKeys/K``. The key version is
    not named because a symmetric decrypt does not take one; Cloud KMS
    selects the version the ciphertext was produced under.

    ``wrapped_key_path`` points at the KMS ciphertext of K_J. That
    ciphertext is not secret and may sit in the adversary-controlled bucket
    alongside the sealed shards, which is the point of wrapping it.

    ``aad`` is bound into the wrap so a ciphertext issued for one job cannot
    be unwrapped as another. It defaults to the job id, which is the
    coarsest useful binding; a deployment may bind epoch as well.

    ``expected_key_digest_hex`` is ``sha256(K_J)``. When present, released
    material that does not match it is refused. This catches a substituted
    ciphertext and a corrupted response without needing the CRC32C round
    trip, and it is the check that makes a silent wrong key impossible.
    """

    source: str
    job_id: str
    kms_key: str | None = None
    wrapped_key_path: str | None = None
    wrapped_key_b64: str | None = None
    aad: bytes | None = None
    expected_key_digest_hex: str | None = None
    request_timeout_s: float = 10.0

    def effective_aad(self) -> bytes:
        return self.aad if self.aad is not None else self.job_id.encode("utf-8")


class KMSTransport:
    """What ``release_job_key`` needs from Cloud KMS. Injectable for tests."""

    def decrypt(self, key_name: str, ciphertext: bytes, aad: bytes) -> bytes:
        raise NotImplementedError

    def principal(self) -> str | None:
        """Identity the request is made as, for the run record. None when it
        cannot be determined, which must not be an error."""
        raise NotImplementedError


class _GoogleRESTTransport(KMSTransport):
    """Cloud KMS over its REST API, using ambient Google credentials.

    REST with ``google-auth`` is used rather than ``google-cloud-kms``
    because ``google-auth`` and ``requests`` are already dependencies of
    this artifact (see requirements.txt) while ``google-cloud-kms`` is not,
    and adding a dependency for one POST would make the local test suite
    depend on a package it does not need. Both are imported LAZILY, the same
    discipline ``gcs_store.py`` and ``ccf_anchor.py`` follow, so this module
    imports cleanly on a machine with no cloud SDK.
    """

    def __init__(self, timeout_s: float = 10.0):
        try:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseUnavailable(
                "google-auth is not installed, so no Cloud KMS call can be "
                "made from this machine") from e
        try:
            creds, _ = google.auth.default(scopes=[_SCOPE])
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseUnavailable(
                "no ambient Google credentials: on an instance this means no "
                "service account is attached") from e
        self._creds = creds
        self._session = AuthorizedSession(creds)
        self._timeout = timeout_s

    def principal(self) -> str | None:
        email = getattr(self._creds, "service_account_email", None)
        if email and email != "default":
            return str(email)
        # GCE credentials report "default" until refreshed, so ask the
        # metadata server, which names the attached service account.
        try:
            import requests
            r = requests.get(_METADATA_EMAIL,
                             headers={"Metadata-Flavor": "Google"},
                             timeout=2.0)
            if r.status_code == 200:
                return r.text.strip()
        except Exception:  # noqa: BLE001 -- absence is not an error
            pass
        return None

    def decrypt(self, key_name: str, ciphertext: bytes, aad: bytes) -> bytes:
        url = f"{_KMS_ENDPOINT}/{key_name}:decrypt"
        body = {"ciphertext": base64.b64encode(ciphertext).decode("ascii")}
        if aad:
            body["additionalAuthenticatedData"] = \
                base64.b64encode(aad).decode("ascii")
        try:
            resp = self._session.post(url, json=body, timeout=self._timeout)
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseUnavailable(
                f"the Cloud KMS decrypt request to {key_name} did not "
                f"complete: {e}") from e

        if resp.status_code in _REFUSAL_STATUSES:
            raise KeyReleaseRefused(
                f"Cloud KMS refused the decrypt of {key_name} with HTTP "
                f"{resp.status_code}: {_short(resp.text)}")
        if resp.status_code != 200:
            raise KeyReleaseUnavailable(
                f"Cloud KMS returned HTTP {resp.status_code} for "
                f"{key_name}: {_short(resp.text)}")
        try:
            plaintext_b64 = resp.json()["plaintext"]
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseRefused(
                "the Cloud KMS response carried no plaintext field") from e
        try:
            return base64.b64decode(plaintext_b64, validate=True)
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseRefused(
                "the Cloud KMS plaintext field is not valid base64") from e


def _short(text: str, limit: int = 400) -> str:
    """A trimmed single-line form of an error body, safe to log.

    Applied only to KMS ERROR bodies, which carry a status and a message and
    never key material; a successful response is never passed through here.
    """
    flat = " ".join((text or "").split())
    return flat[:limit]


def release_job_key(config: KeyReleaseConfig, *,
                    transport: KMSTransport | None = None,
                    provenance: dict | None = None) -> bytes:
    """Return the 32-byte K_J, or raise. Never returns anything else.

    `provenance`, when given, is updated in place with a record of HOW the
    key was obtained: the source, the key resource, the principal, the
    elapsed milliseconds, and the honest attestation label. It never
    receives key material.
    """
    started = time.perf_counter()
    rec: dict = {
        "key_source": config.source,
        "job_id": config.job_id,
        "attested": False,
        "attestation_note": (
            "option C: the principal is an ordinary Google Cloud service "
            "account authorized by IAM, not an attested workload; no "
            "measurement was bound to this release"
        ),
    }

    try:
        if config.source == "bench":
            key = bench_job_key(config.job_id)
            rec["principal"] = None
            rec["kms_key"] = None
            rec["note"] = ("deterministic bench stand-in, not a key release "
                           "and not a security mechanism")
        elif config.source == "kms":
            key = _release_from_kms(config, transport, rec)
        else:
            raise KeyReleaseRefused(
                f"unknown key source {config.source!r}: expected 'kms' or "
                "'bench'. Failing closed rather than guessing.")

        _check_material(key, config)
        rec["released"] = True
        return key
    except (KeyReleaseRefused, KeyReleaseUnavailable) as e:
        rec["released"] = False
        rec["error_class"] = type(e).__name__
        rec["error"] = str(e)
        raise
    finally:
        rec["elapsed_ms"] = (time.perf_counter() - started) * 1000.0
        if provenance is not None:
            provenance.update(rec)


def _release_from_kms(config: KeyReleaseConfig,
                      transport: KMSTransport | None,
                      rec: dict) -> bytes:
    if not config.kms_key:
        raise KeyReleaseRefused(
            "--key-source kms needs a --kms-key resource name")
    ciphertext = _load_wrapped_key(config)
    tr = transport if transport is not None else \
        _GoogleRESTTransport(config.request_timeout_s)
    rec["kms_key"] = config.kms_key
    rec["aad_bound_to"] = config.effective_aad().decode("utf-8",
                                                       errors="replace")
    try:
        rec["principal"] = tr.principal()
    except Exception:  # noqa: BLE001 -- provenance must not break a release
        rec["principal"] = None
    return tr.decrypt(config.kms_key, ciphertext, config.effective_aad())


def _load_wrapped_key(config: KeyReleaseConfig) -> bytes:
    if config.wrapped_key_b64:
        try:
            return base64.b64decode(config.wrapped_key_b64, validate=True)
        except Exception as e:  # noqa: BLE001
            raise KeyReleaseRefused(
                "wrapped_key_b64 is not valid base64") from e
    if not config.wrapped_key_path:
        raise KeyReleaseRefused(
            "--key-source kms needs the wrapped K_J, as a file path or "
            "base64; there is no default and no fallback key")
    p = pathlib.Path(config.wrapped_key_path)
    try:
        blob = p.read_bytes()
    except OSError as e:
        raise KeyReleaseRefused(
            f"the wrapped K_J at {p} cannot be read: {e}") from e
    if not blob:
        raise KeyReleaseRefused(f"the wrapped K_J at {p} is empty")
    return blob


def _check_material(key: bytes, config: KeyReleaseConfig) -> None:
    """Fail closed on material that is not the key we expect."""
    if len(key) != KEY_BYTES:
        raise KeyReleaseRefused(
            f"released material is {len(key)} bytes, not the {KEY_BYTES} a "
            "K_J must be; refusing to derive sealing keys from it")
    if config.expected_key_digest_hex:
        got = hashlib.sha256(key).hexdigest()
        if got != config.expected_key_digest_hex.lower():
            raise KeyReleaseRefused(
                "released material does not match the pinned sha256(K_J), "
                "so it is not this job's key (substituted ciphertext, wrong "
                "key version, or a corrupted response)")
