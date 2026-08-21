"""Tests for sealpoint/attestation.py, the TDX measurement reader.

The quote parser is exercised against SYNTHETIC quotes laid out at the
offsets a live quote was confirmed to use (see the module docstring in
attestation.py for where those offsets come from). That is the right test
double here: what needs pinning is the arithmetic and the refusals, and a
recorded 8000-byte quote would pin the same arithmetic while also committing
one machine's real measurement registers to the repository for no gain.

The freshness check is the test that matters most: a quote whose REPORTDATA
does not echo the challenge must be REFUSED, not recorded, because that is
what a replayed quote looks like.

Run with the collection override this repository documents:
    python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
"""

from __future__ import annotations

import hashlib

import pytest

from ..attestation import (CHALLENGE_BYTES, AttestationMalformed,
                           AttestationUnavailable,
                           admission_attestation_digest, parse_tdx_quote,
                           read_measurement, read_tdx_quote)
from .. import attestation

MRTD = bytes(range(48))
RTMRS = (b"\x10" * 48, b"\x11" * 48, b"\x12" * 48, b"\x13" * 48)
CHALLENGE = bytes(range(CHALLENGE_BYTES))

_HEADER = 48
_BODY_MRTD, _BODY_RTMR0, _BODY_REPORTDATA = 136, 328, 520


def make_quote(*, mrtd: bytes = MRTD, rtmrs=RTMRS,
               report_data: bytes = CHALLENGE, version: int = 4,
               tee_type: int = 0x81, size: int = 8000) -> bytes:
    """A quote shaped like the live one: 8000 bytes, v4, TDX."""
    q = bytearray(size)
    q[0:2] = version.to_bytes(2, "little")
    q[2:4] = (2).to_bytes(2, "little")          # ECDSA-P256 attestation key
    q[4:8] = tee_type.to_bytes(4, "little")

    def put(body_offset: int, data: bytes) -> None:
        start = _HEADER + body_offset
        q[start:start + len(data)] = data

    put(_BODY_MRTD, mrtd)
    for i, r in enumerate(rtmrs):
        put(_BODY_RTMR0 + 48 * i, r)
    put(_BODY_REPORTDATA, report_data)
    return bytes(q)


class TestParsing:
    def test_registers_are_read_from_the_documented_offsets(self):
        m = parse_tdx_quote(make_quote())
        assert m.quote_version == 4
        assert m.tee_type == 0x81
        assert m.mrtd_hex == MRTD.hex()
        assert m.rtmr_hex == tuple(r.hex() for r in RTMRS)
        assert m.report_data_hex == CHALLENGE.hex()
        assert m.quote_bytes == 8000

    def test_digest_is_sha256_over_mrtd_then_the_four_rtmrs_in_order(self):
        m = parse_tdx_quote(make_quote())
        expected = hashlib.sha256(MRTD + b"".join(RTMRS)).hexdigest()
        assert m.digest_hex() == expected

    def test_a_different_rtmr_gives_a_different_digest(self):
        other = (RTMRS[0], RTMRS[1], RTMRS[2], b"\xff" * 48)
        a = parse_tdx_quote(make_quote()).digest_hex()
        b = parse_tdx_quote(make_quote(rtmrs=other)).digest_hex()
        assert a != b

    def test_register_order_is_load_bearing(self):
        """Swapping two registers must change the digest, so the digest is a
        statement about a specific stack rather than a set of bytes."""
        swapped = (RTMRS[1], RTMRS[0], RTMRS[2], RTMRS[3])
        assert (parse_tdx_quote(make_quote(rtmrs=swapped)).digest_hex()
                != parse_tdx_quote(make_quote()).digest_hex())


class TestParserRefusals:
    def test_wrong_version_refused(self):
        with pytest.raises(AttestationMalformed, match="version"):
            parse_tdx_quote(make_quote(version=5))

    def test_sgx_tee_type_refused(self):
        with pytest.raises(AttestationMalformed, match="tee_type"):
            parse_tdx_quote(make_quote(tee_type=0x00))

    def test_truncated_quote_refused(self):
        with pytest.raises(AttestationMalformed, match="at least"):
            parse_tdx_quote(make_quote()[:600])

    def test_empty_quote_refused(self):
        with pytest.raises(AttestationMalformed):
            parse_tdx_quote(b"")


class TestProvenanceCarriesTheLabel:
    def test_record_says_it_is_not_verified(self):
        p = parse_tdx_quote(make_quote()).provenance()
        assert p["verified"] is False
        assert "not" in p["verification_note"]
        assert "third-party verified" in p["verification_note"]
        assert p["measurement_digest"] == parse_tdx_quote(
            make_quote()).digest_hex()

    def test_record_never_uses_the_word_attested(self):
        """The wording limit, mechanised. 'attested' claims a check nobody
        performed; the provenance a results file picks up must not contain it."""
        p = parse_tdx_quote(make_quote()).provenance()
        blob = " ".join(str(v) for v in p.values()).lower()
        assert "attested" not in blob


class TestFreshnessBinding:
    def test_a_quote_that_does_not_echo_the_challenge_is_refused(self, monkeypatch):
        stale = make_quote(report_data=b"\x99" * CHALLENGE_BYTES)
        monkeypatch.setattr(attestation, "read_tdx_quote",
                            lambda challenge, **kw: stale)
        with pytest.raises(AttestationMalformed, match="REPORTDATA"):
            read_measurement(CHALLENGE)

    def test_a_quote_that_echoes_the_challenge_is_accepted(self, monkeypatch):
        monkeypatch.setattr(attestation, "read_tdx_quote",
                            lambda challenge, **kw: make_quote(
                                report_data=challenge))
        m = read_measurement(CHALLENGE)
        assert m.report_data_hex == CHALLENGE.hex()

    def test_admission_digest_fills_reportdata_from_the_recovery_challenge(
            self, monkeypatch):
        """recovery.recover draws a 64-hex-character challenge, which is not 64
        BYTES, so the module must expand it rather than truncate or pad."""
        seen = {}

        def fake(challenge, **kw):
            seen["challenge"] = challenge
            return make_quote(report_data=challenge)

        monkeypatch.setattr(attestation, "read_tdx_quote", fake)
        challenge_hex = "ab" * 32          # what recovery.py produces
        digest = admission_attestation_digest(challenge_hex)

        assert len(seen["challenge"]) == CHALLENGE_BYTES
        assert seen["challenge"] == hashlib.sha512(
            challenge_hex.encode()).digest()
        assert digest == parse_tdx_quote(make_quote(
            report_data=seen["challenge"])).digest_hex()

    def test_two_recoveries_bind_different_hardware_challenges(self, monkeypatch):
        seen = []
        monkeypatch.setattr(attestation, "read_tdx_quote",
                            lambda c, **kw: seen.append(c) or make_quote(
                                report_data=c))
        admission_attestation_digest("aa" * 32)
        admission_attestation_digest("bb" * 32)
        assert seen[0] != seen[1]


class TestReaderRefusals:
    def test_wrong_challenge_length_refused_before_touching_hardware(self):
        with pytest.raises(AttestationMalformed, match="exactly"):
            read_tdx_quote(b"too short")

    def test_absent_configfs_is_unavailable_not_malformed(self, tmp_path):
        """A laptop and a non-confidential VM land here. Neither is an attack,
        so this must not be the security-relevant exception."""
        missing = tmp_path / "no-tsm"
        with pytest.raises(AttestationUnavailable, match="does not exist"):
            read_tdx_quote(CHALLENGE, root=str(missing))

    def test_a_directory_that_is_not_configfs_is_unavailable(self, tmp_path):
        """An ordinary directory accepts the mkdir but has no `provider`
        attribute, which must read as "no TDX here" rather than as a crash."""
        with pytest.raises(AttestationUnavailable):
            read_tdx_quote(CHALLENGE, root=str(tmp_path), name="r0")

    def test_the_report_entry_is_cleaned_up_after_a_failure(self, tmp_path):
        """configfs entries outlive the process, so a leaked one breaks the
        next read. The failure path must still remove it."""
        with pytest.raises(AttestationUnavailable):
            read_tdx_quote(CHALLENGE, root=str(tmp_path), name="r0")
        assert not (tmp_path / "r0").exists()
