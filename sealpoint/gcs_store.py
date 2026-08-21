"""Google Cloud Storage realization of the object store (deployment).

This is the DEPLOYMENT realization of the interface `store.py` defines and
`LocalDirStore` realizes for tests. In the threat model (paper Section 3)
this bucket is fully adversary-controlled: it holds only sealed shards
(AES-256-GCM-SIV ciphertext) and manifests whose digest is anchored, so an
operator who reads, deletes, reorders, or restores objects here learns
nothing and can force nothing except a REFUSAL. Nothing in this module is
a security mechanism; its only job is to be a faithful, honest transport
for bytes the rest of the system already distrusts.

Two properties this module must get exactly right, both of which are about
the SEMANTICS the layers above depend on rather than about performance:

1.  A missing object raises ``KeyError(name)``, never a Google exception.
    `recovery.py` catches ``KeyError`` at both fetch sites (the anchored
    manifest and each sealed shard) and converts it into the clean
    ``RollbackRefused`` refusal that RQ4 counts. A leaked
    ``google.cloud.exceptions.NotFound`` would sail straight past those
    handlers and turn a correct, in-scope refusal into an uncaught crash.

2.  A missing object and a network failure are DIFFERENT EVENTS and must
    never collapse into each other. "The object is not there" is a
    security-relevant refusal; "the request timed out" is an operational
    failure of the transport. Mapping a transient network error onto
    ``KeyError`` would inflate RQ4's refusal count with events that are
    not attacks -- laundering flaky networking into a security result.
    Retries (bounded by ``retry_deadline_s``) exist precisely so that a
    transient failure gets a chance to resolve as itself; whatever
    survives the deadline is raised as ``StoreOperationalError``, which is
    deliberately NOT a ``KeyError`` and therefore crashes loudly instead
    of being silently counted as a refusal.

`google-cloud-storage` is imported LAZILY (same discipline as `storage.py`
with torch), so importing this module -- and running the whole test suite
-- works on a machine that has never installed it.
"""

from __future__ import annotations

from .store import ObjectStore


class StoreOperationalError(RuntimeError):
    """Transport failure that is NOT a statement about object existence.

    Raised when a request fails for any reason other than "no such
    object" and the retry budget is exhausted. Kept distinct from
    ``KeyError`` on purpose: see property 2 in the module docstring. The
    originating exception is preserved as ``__cause__``.
    """


def _real_not_found_class():
    """``google.cloud.exceptions.NotFound`` if the library is installed.

    Returns None when it is not -- which is the normal state on a test
    machine, and must not be an error.
    """
    try:
        from google.cloud.exceptions import NotFound  # lazy, optional
        return NotFound
    except Exception:  # noqa: BLE001 -- absence is expected, not exceptional
        return None


def _is_not_found(exc: BaseException) -> bool:
    """True iff `exc` means "the object does not exist".

    Checked against the real ``NotFound`` class when the library is
    importable. The structural fallback (class name / HTTP 404 code)
    covers the case this module is explicitly built for: an injected fake
    or a vendored client on a machine with no google-cloud-storage
    installed. It matches only on a 404-shaped signal, so a timeout or a
    5xx never reaches the KeyError path.
    """
    real = _real_not_found_class()
    if real is not None and isinstance(exc, real):
        return True
    if type(exc).__name__ == "NotFound":
        return True
    return getattr(exc, "code", None) == 404


class GCSStore(ObjectStore):
    """ObjectStore backed by a Cloud Storage bucket.

    Parameters
    ----------
    bucket:
        Bucket name. The bucket is assumed to already exist; this class
        never creates or configures one, because provisioning is an
        operator action and the operator is the adversary.
    project:
        Optional GCP project for the implicitly-constructed client.
    client:
        Optional pre-built client. Supplying one is how tests inject an
        in-memory fake and how a deployment passes a client configured
        with its own credentials, endpoint, or connection pool. When
        given, google-cloud-storage is never imported.
    retry_deadline_s:
        Total wall-clock budget for the library's retry of one request.
        This is the knob that keeps a transient network failure from
        being read as an attack (module docstring, property 2). Set to
        None to use the library's own default policy.
    prefix:
        Optional key prefix, so one bucket can host several jobs or a
        benchmark run without colliding with production objects.
    """

    def __init__(self, bucket: str, *, project: str | None = None,
                 client=None, retry_deadline_s: float | None = 30.0,
                 prefix: str | None = None):
        if client is None:
            # Lazy import: keeps this module (and the test suite) usable
            # on a machine with no google-cloud-storage. See the module
            # docstring and storage.py's identical treatment of torch.
            from google.cloud import storage as gcs  # noqa: PLC0415
            client = gcs.Client(project=project) if project else gcs.Client()
        self._client = client
        self.bucket_name = bucket
        self.prefix = prefix or ""
        self.retry_deadline_s = retry_deadline_s
        self._bucket = client.bucket(bucket)

    # -- naming ------------------------------------------------------------

    def _key(self, name: str) -> str:
        """Object key for a store name.

        Unlike LocalDirStore, "/" is NOT escaped: Cloud Storage keys are
        flat strings in which "/" is an ordinary character, so the
        pipeline's names (``job/iN/tT/shardK.sealed``) map through
        unchanged and read as a hierarchy in the console.
        """
        return f"{self.prefix}{name}" if self.prefix else name

    # -- retry policy ------------------------------------------------------

    def _retry(self):
        """The library's retry policy bounded by ``retry_deadline_s``.

        Returns None when the caller disabled the deadline or when
        google-cloud-storage is not importable, in which case requests are
        issued with the library's own defaults. Note that this keys off the
        IMPORT and not off whether the client is an injected fake: with the
        library installed a fake client is still handed a retry policy, so a
        fake used with a non-None deadline has to tolerate the ``retry`` and
        ``timeout`` keywords.
        """
        if self.retry_deadline_s is None:
            return None
        try:
            from google.cloud.storage.retry import DEFAULT_RETRY  # noqa: PLC0415
        except Exception:  # noqa: BLE001 -- fake client / library absent
            return None
        # The attribute name changed across api-core versions; both mean
        # "give up after this many seconds of retrying".
        if hasattr(DEFAULT_RETRY, "with_timeout"):
            return DEFAULT_RETRY.with_timeout(self.retry_deadline_s)
        if hasattr(DEFAULT_RETRY, "with_deadline"):
            return DEFAULT_RETRY.with_deadline(self.retry_deadline_s)
        return DEFAULT_RETRY

    def _request_kwargs(self) -> dict:
        retry = self._retry()
        if retry is None:
            return {}
        return {"retry": retry, "timeout": self.retry_deadline_s}

    # -- ObjectStore interface --------------------------------------------

    def put(self, name: str, data: bytes) -> None:
        """Upload one sealed shard or manifest.

        Retrying an upload is safe here even though the library treats
        writes as conditionally idempotent: SealPoint object names are
        coordinate- or content-addressed (`pipeline.py`), so a retried
        put writes byte-identical content to the same key. A put that
        still fails after the retry deadline raises
        ``StoreOperationalError`` -- an operational failure, which for a
        commit means the commit does not happen, not that anything was
        rolled back.
        """
        blob = self._bucket.blob(self._key(name))
        try:
            blob.upload_from_string(
                data, content_type="application/octet-stream",
                **self._request_kwargs())
        except Exception as e:  # noqa: BLE001
            if _is_not_found(e):
                # A 404 on a WRITE is about the bucket, not the object:
                # it is a misconfiguration, not a missing shard, and must
                # not be reported as a refusal.
                raise StoreOperationalError(
                    f"bucket {self.bucket_name!r} not found while writing "
                    f"{name!r}") from e
            raise StoreOperationalError(
                f"upload of {name!r} to {self.bucket_name!r} failed") from e

    def get(self, name: str) -> bytes:
        """Download one object. Raises ``KeyError(name)`` if absent.

        The KeyError translation is load-bearing, not cosmetic:
        `recovery.py` wraps both of its ``store.get`` calls in
        ``except KeyError`` and converts them into ``RollbackRefused``
        ("anchored manifest missing from object store" / "shard
        missing: ..."). Those are the refusals RQ4 counts. Letting a
        ``google.cloud.exceptions.NotFound`` escape would bypass both
        handlers and crash recovery instead of refusing it.

        Everything that is NOT a 404 -- timeouts, DNS failures, 5xx,
        credential errors -- survives the retry deadline as a
        ``StoreOperationalError``, so an operational fault can never be
        miscounted as a security event.
        """
        blob = self._bucket.blob(self._key(name))
        try:
            return blob.download_as_bytes(**self._request_kwargs())
        except Exception as e:  # noqa: BLE001
            if _is_not_found(e):
                raise KeyError(name) from e
            raise StoreOperationalError(
                f"download of {name!r} from {self.bucket_name!r} failed"
            ) from e

    # -- outside the ObjectStore contract ----------------------------------

    def delete(self, name: str) -> bool:
        """Delete an object; True if it existed. NOT part of ObjectStore.

        Provided only so a benchmark run can clean up the objects it
        wrote to a real bucket. No SealPoint protocol path deletes: the
        store is the adversary's domain, and deletion there is something
        the system must SURVIVE (recovery refuses), never something it
        performs as part of a commit.
        """
        blob = self._bucket.blob(self._key(name))
        try:
            blob.delete(**self._request_kwargs())
            return True
        except Exception as e:  # noqa: BLE001
            if _is_not_found(e):
                return False
            raise StoreOperationalError(
                f"delete of {name!r} in {self.bucket_name!r} failed") from e

    def __repr__(self) -> str:  # pragma: no cover - diagnostic only
        return (f"GCSStore(bucket={self.bucket_name!r}, "
                f"prefix={self.prefix!r}, "
                f"retry_deadline_s={self.retry_deadline_s!r})")
