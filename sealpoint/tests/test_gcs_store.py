"""Tests for the Cloud Storage realization of the object store.

These tests never touch the network and never require
google-cloud-storage. They use a hand-written in-memory fake client (not a
mock framework) because the thing under test is the CONTRACT between the
client library's exceptions and the rest of SealPoint, and a hand-written
fake states that contract explicitly instead of hiding it behind
auto-generated attributes.

What each test proves, and why the paper cares:

  roundtrip            GCSStore satisfies the ObjectStore interface that
                       pipeline.py writes through and recovery.py reads
                       through.
  KeyError on missing  recovery.py's refusal path (`except KeyError` ->
                       RollbackRefused) fires. This is the RQ4 refusal.
  NotFound translated  the Google exception does NOT escape; if it did,
                       a clean refusal would become an uncaught crash.
  operational != 404   a timeout is raised as StoreOperationalError, NOT
                       as KeyError, so a flaky network can never be
                       counted as a rollback refusal in RQ4's statistics.
  lazy import          the module has no top-level google import, so the
                       96-test security core keeps running on a machine
                       that has never installed the cloud SDK.
"""

from __future__ import annotations

import ast
import os

import pytest

from sealpoint.gcs_store import (GCSStore, StoreOperationalError,
                                 _is_not_found)


# --------------------------------------------------------------------------
# In-memory fake client. Mirrors only the three calls GCSStore makes:
# client.bucket(name) -> bucket; bucket.blob(key) -> blob;
# blob.upload_from_string / download_as_bytes / delete.
# --------------------------------------------------------------------------

class NotFound(Exception):
    """Stand-in for google.cloud.exceptions.NotFound.

    Named and shaped like the real one (class name + HTTP code) so that
    GCSStore._is_not_found recognizes it structurally on a machine where
    the real google.cloud.exceptions cannot be imported. The real class
    is recognized by isinstance when the library IS installed; the
    dedicated test below checks that arm.
    """

    code = 404


class FakeTimeout(Exception):
    """Stand-in for a transient transport failure (timeout / 5xx / DNS).

    Deliberately carries no 404 signal: the point of the test that uses
    it is that GCSStore must NOT confuse it with a missing object.
    """


class _FakeBlob:
    def __init__(self, store: dict, key: str, fail_with: BaseException | None):
        self._store = store
        self._key = key
        self._fail_with = fail_with

    def upload_from_string(self, data, content_type=None, **_kwargs):
        if self._fail_with is not None:
            raise self._fail_with
        self._store[self._key] = bytes(data)

    def download_as_bytes(self, **_kwargs):
        if self._fail_with is not None:
            raise self._fail_with
        if self._key not in self._store:
            raise NotFound(f"No such object: {self._key}")
        return self._store[self._key]

    def delete(self, **_kwargs):
        if self._fail_with is not None:
            raise self._fail_with
        if self._key not in self._store:
            raise NotFound(f"No such object: {self._key}")
        del self._store[self._key]


class _FakeBucket:
    def __init__(self, objects: dict, fail_with: BaseException | None):
        self.objects = objects
        self._fail_with = fail_with

    def blob(self, key: str) -> _FakeBlob:
        return _FakeBlob(self.objects, key, self._fail_with)


class FakeGCSClient:
    """Minimal in-memory stand-in for google.cloud.storage.Client."""

    def __init__(self, fail_with: BaseException | None = None):
        self.objects: dict[str, bytes] = {}
        self._fail_with = fail_with

    def bucket(self, name: str) -> _FakeBucket:
        self.bucket_name = name
        return _FakeBucket(self.objects, self._fail_with)


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------

class TestGCSStoreContract:
    def test_put_get_roundtrip(self):
        client = FakeGCSClient()
        s = GCSStore("sealpoint-test", client=client)
        name = "job/i0/t100/shard0.sealed"
        blob = os.urandom(4096)
        s.put(name, blob)
        assert s.get(name) == blob
        # Keys pass through unescaped -- "/" is an ordinary character in a
        # Cloud Storage key, unlike LocalDirStore's flattened filenames.
        assert name in client.objects

    def test_prefix_is_applied_to_keys(self):
        client = FakeGCSClient()
        s = GCSStore("b", client=client, prefix="bench/run7/")
        s.put("job/manifests/abc.manifest", b"m")
        assert "bench/run7/job/manifests/abc.manifest" in client.objects
        assert s.get("job/manifests/abc.manifest") == b"m"

    def test_missing_object_raises_KeyError_with_the_name(self):
        """The contract recovery.py depends on for its refusal path."""
        s = GCSStore("b", client=FakeGCSClient())
        with pytest.raises(KeyError) as ei:
            s.get("job/i0/t100/shard3.sealed")
        assert ei.value.args[0] == "job/i0/t100/shard3.sealed"

    def test_NotFound_is_translated_not_propagated(self):
        """A leaked Google exception would crash recovery, not refuse it.

        recovery.py wraps store.get in `except KeyError`; anything else
        escapes that handler. So the assertion is not merely that some
        error is raised, but that the raised type is KeyError and the
        NotFound survives only as the (diagnostic) __cause__.
        """
        s = GCSStore("b", client=FakeGCSClient())
        with pytest.raises(KeyError) as ei:
            s.get("absent")
        assert not isinstance(ei.value, NotFound)
        assert isinstance(ei.value.__cause__, NotFound)

    def test_recovery_style_refusal_path_sees_a_KeyError(self):
        """The exact shape of recovery.py's two fetch sites."""
        s = GCSStore("b", client=FakeGCSClient())
        refused = False
        try:
            s.get("job/manifests/deadbeef.manifest")
        except KeyError:
            refused = True
        assert refused, "missing object must reach the KeyError handler"

    def test_transport_failure_is_NOT_a_KeyError(self):
        """A timeout is an operational failure, never a refusal.

        Conflating the two would let network flakiness inflate RQ4's
        rollback-refusal count with events that are not attacks.
        """
        s = GCSStore("b", client=FakeGCSClient(fail_with=FakeTimeout("boom")))
        with pytest.raises(StoreOperationalError) as ei:
            s.get("anything")
        assert not isinstance(ei.value, KeyError)
        assert isinstance(ei.value.__cause__, FakeTimeout)

    def test_upload_failure_is_operational(self):
        s = GCSStore("b", client=FakeGCSClient(fail_with=FakeTimeout("boom")))
        with pytest.raises(StoreOperationalError):
            s.put("x", b"y")

    def test_delete_reports_absence_without_raising(self):
        client = FakeGCSClient()
        s = GCSStore("b", client=client)
        s.put("x", b"y")
        assert s.delete("x") is True
        assert s.delete("x") is False

    def test_retry_deadline_is_recorded(self):
        s = GCSStore("b", client=FakeGCSClient(), retry_deadline_s=12.5)
        assert s.retry_deadline_s == 12.5
        # What the deadline must do is bound the request, and how that gets
        # expressed depends on whether google-cloud-storage is importable here.
        # `_retry` keys off the IMPORT, not off the client being a fake, so both
        # outcomes are correct behaviour and the contract is what to assert.
        # This previously asserted the empty dict alone, which passed on a
        # workstation without the library and FAILED on the deployment instance
        # where it is installed, leaving the suite red on the one machine whose
        # green suite the artifact claim rests on.
        kw = s._request_kwargs()
        if kw:
            assert kw["timeout"] == 12.5
            assert kw["retry"] is not None
        else:
            assert s._retry() is None

    def test_no_deadline_sends_no_request_kwargs(self):
        # The disabled-deadline path is environment independent: None means use
        # the library's own defaults, so nothing is added to the request and an
        # injected fake is never handed a policy object it cannot implement.
        s = GCSStore("b", client=FakeGCSClient(), retry_deadline_s=None)
        assert s._retry() is None
        assert s._request_kwargs() == {}


class TestPipelineIntegration:
    """GCSStore is substitutable for LocalDirStore in the commit path."""

    def test_commit_and_recover_through_the_fake_gcs_store(self, tmp_path):
        from sealpoint.anchor import LocalFileAnchor
        from sealpoint.crypto import Sealer
        from sealpoint.pipeline import commit
        from sealpoint.recovery import RollbackRefused, recover

        job_key = bytes(range(32))
        store = GCSStore("b", client=FakeGCSClient())
        anchor = LocalFileAnchor(str(tmp_path / "ledger.jsonl"),
                                 b"identity-key-0000000000000000")
        sealer = Sealer(job_key, "job", epoch=0, incarnation=0)
        shards = [os.urandom(1024), os.urandom(1024)]
        res = commit(sealer, store, anchor, step=7, shards=shards)
        assert res.committed

        rec = recover(job_key, "job", ("w0",), ("d0",), anchor, store)
        assert rec.shards == shards
        assert rec.step == 7

        # And the refusal path: the operator deletes a sealed shard from
        # the bucket. GCSStore must turn that into the KeyError that
        # recovery converts into a refusal, not into a crash.
        victim = next(k for k in store._client.objects if k.endswith(".sealed"))
        store.delete(victim)
        with pytest.raises(RollbackRefused) as ei:
            recover(job_key, "job", ("w0",), ("d0",), anchor, store)
        assert "shard missing" in str(ei.value)


class TestLazyImportDiscipline:
    def test_module_has_no_top_level_google_import(self):
        """The whole point of the lazy import.

        A top-level `from google.cloud import storage` would make this
        module -- and anything importing it -- fail on a machine without
        the cloud SDK, taking the security core's test suite with it.
        Checked structurally on the source so the guarantee cannot rot.
        """
        import sealpoint.gcs_store as mod

        with open(mod.__file__, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in tree.body:  # top level only; nested imports are fine
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("google")
                               for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("google")

    def test_importable_without_the_sdk(self):
        """Sanity: the module imported at all in this environment."""
        import sealpoint.gcs_store as mod
        assert issubclass(mod.GCSStore, __import__(
            "sealpoint.store", fromlist=["ObjectStore"]).ObjectStore)


class TestNotFoundRecognition:
    def test_structural_fallback_recognizes_a_404_shaped_error(self):
        assert _is_not_found(NotFound("x"))
        assert not _is_not_found(FakeTimeout("x"))
        assert not _is_not_found(ValueError("x"))

    def test_real_google_NotFound_is_recognized(self):
        """Runs only where google-cloud-storage is genuinely installed.

        No network and no credentials: it constructs the exception class
        directly and checks the isinstance arm of the translation.
        """
        exceptions = pytest.importorskip(
            "google.cloud.exceptions",
            reason="google-cloud-storage not installed; the structural "
                   "fallback arm is covered by the test above")
        assert _is_not_found(exceptions.NotFound("no such object"))

    def test_real_library_notfound_translates_to_KeyError(self):
        exceptions = pytest.importorskip(
            "google.cloud.exceptions",
            reason="google-cloud-storage not installed")
        client = FakeGCSClient(
            fail_with=exceptions.NotFound("no such object"))
        s = GCSStore("b", client=client)
        with pytest.raises(KeyError):
            s.get("absent")
