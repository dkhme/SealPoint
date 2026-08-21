"""Tests for sealpoint/keyrelease.py, the Cloud KMS release of K_J.

Three things are pinned here, in order of how much damage their absence
would do:

1.  **Fail closed.** Every path that does not produce exactly the right 32
    bytes must raise. A module that returned a wrong-but-plausible key would
    seal a checkpoint nothing can ever unseal, and would do it silently.
2.  **Refusal and unavailability stay distinct.** ``KeyReleaseRefused``
    means a policy said no; ``KeyReleaseUnavailable`` means the network
    failed. The negative control in the evaluation counts the first. If a
    timeout could be counted as a refusal, a flaky network would look like a
    working security policy, which is the most flattering possible bug.
3.  **No key material escapes.** Not in an exception message, not in the
    provenance record a results file picks up.

Run with the collection override this repository documents:
    python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
"""

from __future__ import annotations

import ast
import hashlib
import json
import pathlib

import pytest

from ..keyrelease import (KEY_BYTES, KMSTransport, KeyReleaseConfig,
                          KeyReleaseRefused, KeyReleaseUnavailable,
                          bench_job_key, release_job_key)

JOB = "sealpoint-test-job"
K_J = bytes(range(32))
K_J_DIGEST = hashlib.sha256(K_J).hexdigest()
WRAPPED = b"a-kms-ciphertext-blob"


class FakeKMS(KMSTransport):
    """Records what it was asked, answers with whatever it was told to."""

    def __init__(self, plaintext: bytes = K_J, *, principal: str | None = None,
                 raises: BaseException | None = None):
        self._plaintext = plaintext
        self._principal = principal
        self._raises = raises
        self.calls: list[tuple[str, bytes, bytes]] = []

    def decrypt(self, key_name: str, ciphertext: bytes, aad: bytes) -> bytes:
        self.calls.append((key_name, ciphertext, aad))
        if self._raises is not None:
            raise self._raises
        return self._plaintext

    def principal(self) -> str | None:
        return self._principal


def kms_cfg(tmp_path, **over) -> KeyReleaseConfig:
    blob = tmp_path / "K_J.wrapped"
    blob.write_bytes(WRAPPED)
    base = dict(source="kms", job_id=JOB,
                kms_key="projects/p/locations/us-central1/keyRings/r/"
                        "cryptoKeys/k",
                wrapped_key_path=str(blob))
    base.update(over)
    return KeyReleaseConfig(**base)


class TestBenchStandIn:
    def test_returns_a_32_byte_key(self):
        assert len(release_job_key(
            KeyReleaseConfig(source="bench", job_id=JOB))) == KEY_BYTES

    def test_is_deterministic_across_ranks(self):
        cfg = KeyReleaseConfig(source="bench", job_id=JOB)
        assert release_job_key(cfg) == release_job_key(cfg)

    def test_different_jobs_get_different_keys(self):
        a = release_job_key(KeyReleaseConfig(source="bench", job_id="a"))
        b = release_job_key(KeyReleaseConfig(source="bench", job_id="b"))
        assert a != b

    def test_matches_the_formula_earlier_runs_were_recorded_under(self):
        """Runs recorded before this module existed used exactly this
        expression in bench/distributed_commit. If it drifts, a new bench run
        is not comparable with an old one, and nothing would say so."""
        expected = hashlib.sha256(
            ("sealpoint-bench-job-key:" + JOB).encode()).digest()
        assert bench_job_key(JOB) == expected

    def test_the_driver_defers_to_this_definition(self):
        from ..bench.distributed_commit import _bench_job_key
        assert _bench_job_key(JOB) == bench_job_key(JOB)

    def test_provenance_says_it_is_not_a_release(self):
        prov: dict = {}
        release_job_key(KeyReleaseConfig(source="bench", job_id=JOB),
                        provenance=prov)
        assert prov["key_source"] == "bench"
        assert prov["attested"] is False
        assert prov["released"] is True
        assert prov["principal"] is None
        assert "not a key release" in prov["note"]


class TestKMSHappyPath:
    def test_returns_the_unwrapped_key(self, tmp_path):
        assert release_job_key(kms_cfg(tmp_path),
                               transport=FakeKMS()) == K_J

    def test_passes_the_key_name_and_the_ciphertext_through(self, tmp_path):
        tr = FakeKMS()
        release_job_key(kms_cfg(tmp_path), transport=tr)
        name, ct, _ = tr.calls[0]
        assert name.endswith("/cryptoKeys/k")
        assert ct == WRAPPED

    def test_aad_defaults_to_the_job_id(self, tmp_path):
        """The wrap is bound to a job, so a ciphertext issued for one job
        cannot be unwrapped as another."""
        tr = FakeKMS()
        release_job_key(kms_cfg(tmp_path), transport=tr)
        assert tr.calls[0][2] == JOB.encode()

    def test_explicit_aad_overrides(self, tmp_path):
        tr = FakeKMS()
        release_job_key(kms_cfg(tmp_path, aad=b"job|epoch=7"), transport=tr)
        assert tr.calls[0][2] == b"job|epoch=7"

    def test_a_base64_wrapped_key_needs_no_file(self):
        import base64
        cfg = KeyReleaseConfig(
            source="kms", job_id=JOB, kms_key="projects/p/x",
            wrapped_key_b64=base64.b64encode(WRAPPED).decode())
        tr = FakeKMS()
        assert release_job_key(cfg, transport=tr) == K_J
        assert tr.calls[0][1] == WRAPPED

    def test_provenance_records_how_without_recording_what(self, tmp_path):
        prov: dict = {}
        release_job_key(kms_cfg(tmp_path), transport=FakeKMS(
            principal="sealpoint-worker-a@p.iam.gserviceaccount.com"),
            provenance=prov)
        assert prov["key_source"] == "kms"
        assert prov["released"] is True
        assert prov["principal"].startswith("sealpoint-worker-a@")
        assert prov["aad_bound_to"] == JOB
        assert prov["elapsed_ms"] >= 0.0
        assert prov["attested"] is False

    def test_provenance_names_the_platform_limit(self, tmp_path):
        prov: dict = {}
        release_job_key(kms_cfg(tmp_path), transport=FakeKMS(), provenance=prov)
        assert "IAM" in prov["attestation_note"]
        assert "not an attested workload" in prov["attestation_note"]


class TestFailClosed:
    def test_short_key_refused(self, tmp_path):
        with pytest.raises(KeyReleaseRefused, match="31 bytes"):
            release_job_key(kms_cfg(tmp_path),
                            transport=FakeKMS(plaintext=b"\x00" * 31))

    def test_long_key_refused(self, tmp_path):
        with pytest.raises(KeyReleaseRefused, match="not the 32"):
            release_job_key(kms_cfg(tmp_path),
                            transport=FakeKMS(plaintext=b"\x00" * 64))

    def test_pinned_digest_accepts_the_right_key(self, tmp_path):
        cfg = kms_cfg(tmp_path, expected_key_digest_hex=K_J_DIGEST)
        assert release_job_key(cfg, transport=FakeKMS()) == K_J

    def test_pinned_digest_refuses_a_substituted_key(self, tmp_path):
        """A 32-byte answer of the right SHAPE from the wrong ciphertext is the
        dangerous case: without the pin it would be accepted and would seal a
        checkpoint under a key no later recovery can reproduce."""
        cfg = kms_cfg(tmp_path, expected_key_digest_hex=K_J_DIGEST)
        with pytest.raises(KeyReleaseRefused, match="pinned sha256"):
            release_job_key(cfg, transport=FakeKMS(plaintext=b"\xff" * 32))

    def test_pinned_digest_is_case_insensitive(self, tmp_path):
        cfg = kms_cfg(tmp_path,
                      expected_key_digest_hex=K_J_DIGEST.upper())
        assert release_job_key(cfg, transport=FakeKMS()) == K_J

    def test_unknown_source_refused(self):
        with pytest.raises(KeyReleaseRefused, match="unknown key source"):
            release_job_key(KeyReleaseConfig(source="whatever", job_id=JOB))

    def test_kms_without_a_key_name_refused(self):
        cfg = KeyReleaseConfig(source="kms", job_id=JOB,
                               wrapped_key_b64="AAAA")
        with pytest.raises(KeyReleaseRefused, match="--kms-key"):
            release_job_key(cfg, transport=FakeKMS())

    def test_kms_without_a_wrapped_key_refused(self):
        cfg = KeyReleaseConfig(source="kms", job_id=JOB,
                               kms_key="projects/p/x")
        with pytest.raises(KeyReleaseRefused, match="no default and no "
                                                   "fallback"):
            release_job_key(cfg, transport=FakeKMS())

    def test_missing_wrapped_key_file_refused(self, tmp_path):
        cfg = KeyReleaseConfig(source="kms", job_id=JOB,
                               kms_key="projects/p/x",
                               wrapped_key_path=str(tmp_path / "absent"))
        with pytest.raises(KeyReleaseRefused, match="cannot be read"):
            release_job_key(cfg, transport=FakeKMS())

    def test_empty_wrapped_key_file_refused(self, tmp_path):
        blob = tmp_path / "empty"
        blob.write_bytes(b"")
        cfg = KeyReleaseConfig(source="kms", job_id=JOB,
                               kms_key="projects/p/x",
                               wrapped_key_path=str(blob))
        with pytest.raises(KeyReleaseRefused, match="is empty"):
            release_job_key(cfg, transport=FakeKMS())

    def test_malformed_base64_refused(self):
        cfg = KeyReleaseConfig(source="kms", job_id=JOB,
                               kms_key="projects/p/x",
                               wrapped_key_b64="not base64 at all!!")
        with pytest.raises(KeyReleaseRefused, match="not valid base64"):
            release_job_key(cfg, transport=FakeKMS())

    def test_no_transport_call_happens_when_config_is_incomplete(self):
        """Fail before the network, so a misconfigured run cannot produce a
        Data Access log entry that looks like a real release attempt."""
        tr = FakeKMS()
        with pytest.raises(KeyReleaseRefused):
            release_job_key(KeyReleaseConfig(source="kms", job_id=JOB),
                            transport=tr)
        assert tr.calls == []


class TestRefusalIsNotUnavailability:
    def test_a_denial_propagates_as_a_refusal(self, tmp_path):
        denied = KeyReleaseRefused("Cloud KMS refused ... HTTP 403")
        with pytest.raises(KeyReleaseRefused):
            release_job_key(kms_cfg(tmp_path),
                            transport=FakeKMS(raises=denied))

    def test_a_transport_failure_is_not_a_refusal(self, tmp_path):
        """The discipline test. If this ever fails, a timed-out request could
        be counted as a policy refusal in the evaluation."""
        broken = KeyReleaseUnavailable("the request did not complete")
        with pytest.raises(KeyReleaseUnavailable) as e:
            release_job_key(kms_cfg(tmp_path),
                            transport=FakeKMS(raises=broken))
        assert not isinstance(e.value, KeyReleaseRefused)

    def test_neither_class_returns_bytes(self, tmp_path):
        for exc in (KeyReleaseRefused("no"), KeyReleaseUnavailable("down")):
            with pytest.raises((KeyReleaseRefused, KeyReleaseUnavailable)):
                release_job_key(kms_cfg(tmp_path),
                                transport=FakeKMS(raises=exc))

    def test_provenance_is_written_even_when_the_release_fails(self, tmp_path):
        """A refusal is the observable in the negative control, so it has to be
        recorded as carefully as a success."""
        prov: dict = {}
        with pytest.raises(KeyReleaseRefused):
            release_job_key(kms_cfg(tmp_path), provenance=prov,
                            transport=FakeKMS(
                                raises=KeyReleaseRefused("HTTP 403")))
        assert prov["released"] is False
        assert prov["error_class"] == "KeyReleaseRefused"
        assert "403" in prov["error"]
        assert prov["elapsed_ms"] >= 0.0


class TestNoKeyMaterialEscapes:
    def test_provenance_never_carries_the_key(self, tmp_path):
        prov: dict = {}
        release_job_key(kms_cfg(tmp_path), transport=FakeKMS(), provenance=prov)
        blob = json.dumps(prov)
        assert K_J.hex() not in blob
        assert K_J.hex()[:16] not in blob

    def test_a_refusal_message_never_carries_the_key(self, tmp_path):
        cfg = kms_cfg(tmp_path, expected_key_digest_hex=K_J_DIGEST)
        wrong = b"\xab" * 32
        with pytest.raises(KeyReleaseRefused) as e:
            release_job_key(cfg, transport=FakeKMS(plaintext=wrong))
        assert wrong.hex() not in str(e.value)
        assert wrong.hex()[:16] not in str(e.value)

    def test_bench_provenance_never_carries_the_key(self):
        prov: dict = {}
        key = release_job_key(KeyReleaseConfig(source="bench", job_id=JOB),
                              provenance=prov)
        assert key.hex() not in json.dumps(prov)


class TestImportsStayLazy:
    def test_no_cloud_library_is_imported_at_module_level(self):
        """Same guarantee gcs_store.py gives, checked the same way: the whole
        test suite, and every offline tool, must import this module on a
        machine that has never installed a cloud SDK."""
        src = (pathlib.Path(__file__).parent.parent
               / "keyrelease.py").read_text()
        tree = ast.parse(src)
        top_level = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_level += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                top_level.append(node.module or "")
        for name in top_level:
            assert not name.startswith("google"), \
                f"{name} must be imported lazily, not at module level"
            assert name != "requests", \
                "requests must be imported lazily, not at module level"
