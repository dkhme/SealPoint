"""Hardware measurement of a confidential worker (Intel TDX), for the
``attestation_digests`` field of ``anchor.AdmissionRecord``.

WHAT THIS MODULE DOES, AND THE ONE THING IT DOES NOT DO
-------------------------------------------------------
It reads a genuine Intel TDX quote out of the running guest, parses the
launch and runtime measurement registers (MRTD and RTMR0 through RTMR3),
and reduces them to one hex digest that a group carries into its admission
record. The quote is obtained through the kernel's configfs-tsm interface,
which needs no Google Cloud API call, no quota request, and no
allow-listing: a stock Ubuntu image on an instance created with
``--confidential-compute-type=TDX`` exposes it.

What it does NOT do is VERIFY the quote. Checking the Intel signature
requires Intel Provisioning Certification Service collateral (the PCK
certificate chain, the TCB info, and the QE identity), which this artifact
does not fetch. The quote's own ECDSA signature and certification data are
read past, not validated.

That distinction is not pedantic, it is the whole claim boundary, so the
wording is fixed:

    a genuine hardware measurement, recorded but not third-party verified

The word "attested" is WRONG for what this module produces and must not
appear in the paper, the provenance, or a commit message describing it. An
attestation is a statement some verifier has checked. This is a statement
the local guest reports about itself, whose signature nobody checked. It is
still worth recording, for two reasons that survive the missing
verification:

1.  ``REPORTDATA`` echoes a caller-supplied 64-byte challenge, and this
    module REFUSES a quote whose ``REPORTDATA`` does not equal the
    challenge it asked for. So the measurement is bound to the recovery
    that requested it and cannot be a replay of an older quote. That is
    exactly the property ``AdmissionRecord.challenge`` exists to provide
    for the ledger record, applied one layer down.
2.  MRTD and the RTMRs are produced by hardware and firmware the guest
    cannot rewrite, so two genuinely different worker instances that run
    different images produce different digests. The digest therefore
    distinguishes memberships even though it proves nothing to a remote
    party.

WHY THE DIGEST IS OVER MRTD AND ALL FOUR RTMRs
----------------------------------------------
MRTD alone covers the initial TD memory, which on a cloud instance is the
virtual firmware, so on its own it identifies the provider's boot blob
rather than this worker. RTMR0 through RTMR3 extend over the boot chain and
the kernel and its command line. Folding all five together yields a value
that changes when the worker's software stack changes, which is the
property the membership tuple needs. The digest is ordered and
length-fixed (five 48-byte registers), so it is unambiguous.

WHERE THE OFFSETS COME FROM
---------------------------
The layout constants below were CONFIRMED against a live quote on a
``c3-standard-4`` with ``--confidential-compute-type=TDX`` on
2026-07-30: ``provider`` read ``tdx_guest``, ``outblob`` was 8000 bytes,
the header reported version 4 and ``tee_type`` 0x81, and ``REPORTDATA``
equalled the 64 bytes written to ``inblob``. They are not copied from a
specification this artifact never ran against.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
from dataclasses import dataclass

# The kernel's TEE Security Manager interface. Present only on a
# confidential guest whose kernel has CONFIG_TSM_REPORTS and whose configfs
# is mounted, which is the normal state on Ubuntu 24.04 under TDX.
TSM_REPORT_ROOT = "/sys/kernel/config/tsm/report"

CHALLENGE_BYTES = 64        # size of REPORTDATA, so the whole field is used

# TDX quote v4. The 48-byte header is followed by the TD report body; the
# offsets below are into the BODY, and `_abs` converts to quote offsets, so
# the arithmetic is checkable against Intel's structure names rather than
# being a set of unexplained absolute numbers.
_HEADER_BYTES = 48
_BODY_MRTD = 136            # TDREPORT.mrtd
_BODY_RTMR0 = 328           # TDREPORT.rtmr[0]; rtmr[i] is contiguous
_BODY_REPORTDATA = 520      # TDREPORT.reportdata
_BODY_BYTES = 584           # size of the TD report body
_MEASUREMENT_BYTES = 48     # each of MRTD and RTMR0..3 is SHA-384 sized
_N_RTMR = 4

EXPECTED_QUOTE_VERSION = 4
EXPECTED_TEE_TYPE = 0x81    # TDX; 0x00 would be SGX


def _abs(body_offset: int) -> int:
    return _HEADER_BYTES + body_offset


class AttestationUnavailable(RuntimeError):
    """No hardware measurement can be obtained on this machine.

    Raised when configfs-tsm is absent, when the provider is not TDX, or
    when the guest denies the read. This is an OPERATIONAL statement about
    the platform, deliberately NOT a security statement about a worker: a
    laptop and a non-confidential VM both land here, and neither is an
    attack. Callers that require a measurement must treat it as fatal;
    callers that record one opportunistically may record its absence.
    """


class AttestationMalformed(ValueError):
    """The quote does not parse, or does not answer the challenge asked.

    This one IS security-relevant and must fail closed. It covers a quote
    of the wrong version or TEE type, a truncated quote, and, most
    importantly, a quote whose ``REPORTDATA`` does not equal the challenge
    supplied, which is what a replayed quote looks like.
    """


@dataclass(frozen=True)
class TDXMeasurements:
    """Parsed measurement registers of one TDX guest, all hex."""

    quote_version: int
    tee_type: int
    mrtd_hex: str
    rtmr_hex: tuple[str, str, str, str]
    report_data_hex: str
    quote_bytes: int          # length of the quote these came out of

    def digest_hex(self) -> str:
        """sha256(MRTD || RTMR0 || RTMR1 || RTMR2 || RTMR3), hex.

        This is the value that goes into
        ``AdmissionRecord.attestation_digests``.
        """
        h = hashlib.sha256()
        h.update(bytes.fromhex(self.mrtd_hex))
        for r in self.rtmr_hex:
            h.update(bytes.fromhex(r))
        return h.hexdigest()

    def provenance(self) -> dict:
        """Run-record form. Carries the honest label with the numbers, so a
        reader of a results file cannot pick up the digest without it."""
        return {
            "source": "intel_tdx_configfs_tsm",
            "quote_version": self.quote_version,
            "tee_type": hex(self.tee_type),
            "quote_bytes": self.quote_bytes,
            "mrtd": self.mrtd_hex,
            "rtmr": list(self.rtmr_hex),
            "measurement_digest": self.digest_hex(),
            "verified": False,
            "verification_note": (
                "genuine hardware measurement, recorded but not "
                "third-party verified: the quote signature was not checked "
                "against Intel PCS collateral"
            ),
        }


def parse_tdx_quote(quote: bytes) -> TDXMeasurements:
    """Parse a TDX quote v4. Raises AttestationMalformed on anything odd."""
    need = _abs(_BODY_BYTES)
    if len(quote) < need:
        raise AttestationMalformed(
            f"quote is {len(quote)} bytes, need at least {need} for the "
            "v4 header plus TD report body")

    version = int.from_bytes(quote[0:2], "little")
    tee_type = int.from_bytes(quote[4:8], "little")
    if version != EXPECTED_QUOTE_VERSION:
        raise AttestationMalformed(
            f"quote version {version}, expected {EXPECTED_QUOTE_VERSION}")
    if tee_type != EXPECTED_TEE_TYPE:
        raise AttestationMalformed(
            f"tee_type {hex(tee_type)}, expected "
            f"{hex(EXPECTED_TEE_TYPE)} (TDX)")

    def reg(body_offset: int) -> str:
        start = _abs(body_offset)
        return quote[start:start + _MEASUREMENT_BYTES].hex()

    rtmrs = tuple(reg(_BODY_RTMR0 + i * _MEASUREMENT_BYTES)
                  for i in range(_N_RTMR))
    rd_start = _abs(_BODY_REPORTDATA)
    report_data = quote[rd_start:rd_start + CHALLENGE_BYTES].hex()

    return TDXMeasurements(
        quote_version=version,
        tee_type=tee_type,
        mrtd_hex=reg(_BODY_MRTD),
        rtmr_hex=rtmrs,           # type: ignore[arg-type]
        report_data_hex=report_data,
        quote_bytes=len(quote),
    )


def read_tdx_quote(challenge: bytes, *, root: str = TSM_REPORT_ROOT,
                   name: str | None = None) -> bytes:
    """Return the raw TDX quote binding `challenge` into REPORTDATA.

    Needs write access to configfs, which in practice means root. The
    report directory is removed again on the way out, successfully or not,
    because configfs entries are process-independent and a leaked one makes
    the next call collide.
    """
    if len(challenge) != CHALLENGE_BYTES:
        raise AttestationMalformed(
            f"challenge must be exactly {CHALLENGE_BYTES} bytes, "
            f"got {len(challenge)}")

    base = pathlib.Path(root)
    if not base.is_dir():
        raise AttestationUnavailable(
            f"{root} does not exist: this guest has no configfs-tsm report "
            "interface, so it is not a TDX confidential VM (or configfs is "
            "not mounted)")

    entry = base / (name or f"sealpoint-{os.getpid()}")
    try:
        entry.mkdir(exist_ok=False)
    except FileExistsError as e:
        raise AttestationUnavailable(
            f"{entry} already exists; a previous read did not clean up") from e
    except OSError as e:
        raise AttestationUnavailable(
            f"cannot create {entry}: {e}") from e

    try:
        provider = (entry / "provider").read_text().strip()
        if "tdx" not in provider.lower():
            raise AttestationUnavailable(
                f"configfs-tsm provider is {provider!r}, not a TDX guest; "
                "this module parses TDX quotes only")
        (entry / "inblob").write_bytes(challenge)
        quote = (entry / "outblob").read_bytes()
    except AttestationUnavailable:
        raise
    except OSError as e:
        raise AttestationUnavailable(
            f"reading a quote from {entry} failed: {e}") from e
    finally:
        try:
            entry.rmdir()
        except OSError:
            pass
    if not quote:
        raise AttestationMalformed("outblob returned zero bytes")
    return quote


def read_measurement(challenge: bytes, *, root: str = TSM_REPORT_ROOT,
                     name: str | None = None) -> TDXMeasurements:
    """Read, parse, and CHECK a measurement against `challenge`.

    The check is the point: a quote whose REPORTDATA does not echo the
    challenge is refused rather than recorded, so a stale or replayed quote
    cannot reach an admission record.
    """
    quote = read_tdx_quote(challenge, root=root, name=name)
    m = parse_tdx_quote(quote)
    if m.report_data_hex != challenge.hex():
        raise AttestationMalformed(
            "REPORTDATA does not echo the challenge supplied, so this quote "
            "is not bound to this recovery (stale or replayed quote)")
    return m


def admission_attestation_digest(challenge_hex: str, *,
                                 root: str = TSM_REPORT_ROOT) -> str:
    """The one hex string this worker contributes to
    ``AdmissionRecord.attestation_digests``.

    `challenge_hex` is the recovery's own freshness challenge (see
    ``recovery.recover``, which draws 32 random bytes as 64 hex characters).
    It is hashed to exactly ``CHALLENGE_BYTES`` so that any challenge
    length the protocol chooses still fills REPORTDATA, and so the value
    written to hardware is not the challenge itself.
    """
    nonce = hashlib.sha512(challenge_hex.encode("utf-8")).digest()
    return read_measurement(nonce, root=root).digest_hex()
