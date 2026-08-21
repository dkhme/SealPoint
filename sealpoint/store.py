"""Object-store interface (Cloud Storage in deployment; the adversary's
domain in the threat model).

Everything placed here is ciphertext or a manifest whose digest lives in
the anchor -- the store is trusted for NOTHING. LocalDirStore is the test
realization and doubles as the adversarial harness's attack surface: the
harness "is" the operator, so it mutates the directory directly (restoring
old objects, deleting shards, swapping manifests) to exercise every
refusal path.
"""

from __future__ import annotations

import os


class ObjectStore:
    def put(self, name: str, data: bytes) -> None:
        raise NotImplementedError

    def get(self, name: str) -> bytes:
        """Raises KeyError if the object does not exist."""
        raise NotImplementedError


class LocalDirStore(ObjectStore):
    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)

    def _path(self, name: str) -> str:
        safe = name.replace("/", "__")
        return os.path.join(self.root, safe)

    def put(self, name: str, data: bytes) -> None:
        with open(self._path(name), "wb") as f:
            f.write(data)

    def get(self, name: str) -> bytes:
        p = self._path(name)
        if not os.path.exists(p):
            raise KeyError(name)
        with open(p, "rb") as f:
            return f.read()
