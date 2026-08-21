"""Manifest and Merkle root (paper Section 4, "The Manifest and the Commit
Point").

The manifest M carries: the Merkle root r over the shard digests h_i, the
job identity, the membership epoch e, the step t, the SEALING incarnation
iota, and the layout metadata DCP needs for load-time re-sharding. Its
canonical digest H(M), together with (t, e), is what rank 0 appends to the
anchor as the atomic commit point.

NOTE on the sealing incarnation field: the commit record on the ledger is
(H(M), t, e) and does NOT carry iota, but recovery must re-derive the
UNSEALING key K_iota_seal = HKDF(K_J, J || e || iota_seal) for the
incarnation that sealed the committed shards. The manifest therefore
records iota_seal explicitly; it is integrity-bound because H(M) is
anchored. (This field was added when implementation surfaced the gap:
without it, a recovering group knows e from the commit record but has no
authenticated source for iota_seal.)

Digests are SHA-256 over the CIPHERTEXT c_i (the paper's h_i <- H(c_i)):
integrity is checked before any decryption is attempted.

Merkle tree: leaves are SHA256(0x00 || h_i) in shard-index order, internal
nodes SHA256(0x01 || left || right); an odd node is promoted unpaired to
the next level (no duplication, avoiding CVE-2012-2459-style ambiguity).
The leaf/node domain-separation prefixes prevent an internal node being
reinterpreted as a leaf.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


def shard_digest(ciphertext: bytes) -> bytes:
    """h_i = SHA-256(c_i)."""
    return hashlib.sha256(ciphertext).digest()


def merkle_root(digests: list[bytes]) -> bytes:
    """Root r over shard digests in shard-index order."""
    if not digests:
        raise ValueError("cannot build a Merkle root over zero shards")
    level = [hashlib.sha256(b"\x00" + d).digest() for d in digests]
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level) - 1, 2):
            nxt.append(hashlib.sha256(b"\x01" + level[i]
                                      + level[i + 1]).digest())
        if len(level) % 2 == 1:
            nxt.append(level[-1])  # promote unpaired node
        level = nxt
    return level[0]


@dataclass(frozen=True)
class ShardEntry:
    name: str          # object-store key of the sealed shard
    index: int         # shard_index bound into nonce and AAD
    size: int          # ciphertext size in bytes
    digest_hex: str    # h_i, hex


@dataclass(frozen=True)
class Manifest:
    job_id: str
    epoch: int
    step: int
    seal_incarnation: int          # iota of the incarnation that sealed
    shards: tuple[ShardEntry, ...]
    layout: dict = field(default_factory=dict)  # DCP re-sharding metadata
    version: int = 1

    def root_hex(self) -> str:
        return merkle_root(
            [bytes.fromhex(s.digest_hex) for s in self.shards]).hex()

    def canonical_bytes(self) -> bytes:
        """Deterministic serialization; H(M) is SHA-256 over these bytes."""
        obj = {
            "version": self.version,
            "job_id": self.job_id,
            "epoch": self.epoch,
            "step": self.step,
            "seal_incarnation": self.seal_incarnation,
            "merkle_root": self.root_hex(),
            "shards": [
                {"name": s.name, "index": s.index, "size": s.size,
                 "digest": s.digest_hex}
                for s in sorted(self.shards, key=lambda s: s.index)
            ],
            "layout": self.layout,
        }
        return json.dumps(obj, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")

    def digest(self) -> bytes:
        """H(M): what the commit record anchors."""
        return hashlib.sha256(self.canonical_bytes()).digest()

    @staticmethod
    def from_canonical_bytes(raw: bytes) -> "Manifest":
        obj = json.loads(raw.decode("utf-8"))
        shards = tuple(ShardEntry(name=s["name"], index=s["index"],
                                  size=s["size"], digest_hex=s["digest"])
                       for s in obj["shards"])
        m = Manifest(job_id=obj["job_id"], epoch=obj["epoch"],
                     step=obj["step"],
                     seal_incarnation=obj["seal_incarnation"],
                     shards=shards, layout=obj["layout"],
                     version=obj["version"])
        # Refuse a manifest whose recorded root disagrees with its own
        # shard list -- fail-closed even on this internal inconsistency.
        if m.root_hex() != obj["merkle_root"]:
            raise ValueError(
                "manifest merkle_root does not match its shard digests")
        return m
