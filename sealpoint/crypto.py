"""Sealing and key derivation (paper Section 4, two-phase pipeline).

Security invariants enforced here -- each traces to the paper:

1. Sealing is AES-256-GCM-SIV (misuse-resistant), never bare GCM.
   Bare GCM exists in this module ONLY behind ``ablation=True`` for the
   GCM-vs-GCM-SIV throughput ablation of RQ1/RQ4; it must never be the
   default and never appear in a deployment path.

2. Sealing keys are PER-INCARNATION, derived by HKDF-SHA256 from the job
   data-encryption key K_J and the tuple (job_id, epoch, incarnation).
   The incarnation number is the ledger index of the incarnation's
   admission record (anchor.py), which the ledger never issues twice, so
   no two incarnations ever share a sealing key. This is what closes the
   crash/re-execution nonce-reuse channel: re-executing step t after an
   unanchored crash happens in a NEW incarnation under a NEW key, so the
   (key, nonce) pair never repeats even though (step, shard) does.

3. Within one incarnation the nonce is deterministic: 12 bytes =
   step (8 bytes BE) || shard_index (4 bytes BE). A (step, shard) pair is
   sealed at most once per incarnation (re-execution requires recovery,
   which advances the incarnation), so nonces never repeat under one key.

4. The AEAD associated data binds each ciphertext to its full coordinates
   (job_id, epoch, incarnation, step, shard_index). This is an
   implementation-level strengthening of G2: a ciphertext presented at
   any coordinate other than the one it was sealed at fails
   authentication even before the Merkle-root check.
"""

from __future__ import annotations

import json
import struct

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, AESGCMSIV
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEY_BYTES = 32          # AES-256
NONCE_BYTES = 12
_HKDF_INFO_PREFIX = b"sealpoint/incarnation-key/v1"

# Largest plaintext one AEAD invocation accepts. `cryptography` 49 raises
# OverflowError("Data or associated data too long. Max 2**31 - 1 bytes")
# above this, whatever the mode itself allows: RFC 8452 permits about 2**36
# bytes per invocation, some 64 GiB. The ceiling is therefore a property of
# the dependency, not of AES-GCM-SIV, which is the same shape as the RQ1a
# result where the measured cost of the mode turned out to be a property of
# the library.
#
# It matters because DCP writes one file per rank: sealing each file whole
# put a hard 2 GiB ceiling on a system whose target configuration is 21 GiB
# per rank. storage.py chunks files below this limit; the checks below are
# the backstop for every other caller, and they refuse by name rather than
# letting an OverflowError surface from three frames inside a dependency.
AEAD_MAX_SHARD_BYTES = 2 ** 31 - 1


class ShardTooLarge(ValueError):
    """A single shard exceeds what one AEAD invocation can seal or unseal.

    Named rather than generic because the caller's remedy is specific:
    chunk the shard (see ``storage.DEFAULT_CHUNK_BYTES``). It is a
    ValueError so that existing callers catching ValueError around a
    commit keep behaving as they did.
    """


def check_shard_size(step: int, shard_index: int, nbytes: int,
                     kind: str = "plaintext") -> None:
    """Raise ShardTooLarge if one shard is too big for one AEAD call.

    Exposed because the check is worth making before a caller commits
    resources, not only at the moment of sealing: ``pipeline.commit``
    calls it up front because ``SealPool.seal_all`` first copies the whole
    state into a shared-memory block, so a refusal discovered inside a
    worker process would mean allocating tens of gigabytes before saying
    the obvious thing.
    """
    if nbytes > AEAD_MAX_SHARD_BYTES:
        raise ShardTooLarge(
            f"shard {shard_index} at step {step} is {nbytes} {kind} bytes, "
            f"above the {AEAD_MAX_SHARD_BYTES} bytes one AEAD invocation "
            "accepts; chunk it before sealing "
            "(storage.DEFAULT_CHUNK_BYTES)")


def derive_incarnation_key(job_key: bytes, job_id: str, epoch: int,
                           incarnation: int) -> bytes:
    """K_iota = HKDF-SHA256(K_J, info = prefix || len(J) || J || e || iota).

    Mirrors Algorithm 2's derivation line. The job_id is length-prefixed so
    the (job_id, epoch, incarnation) encoding is injective.
    """
    if len(job_key) != KEY_BYTES:
        raise ValueError("job key must be 32 bytes (AES-256)")
    if epoch < 0 or incarnation < 0:
        raise ValueError("epoch and incarnation must be non-negative")
    jid = job_id.encode("utf-8")
    info = (_HKDF_INFO_PREFIX
            + struct.pack(">I", len(jid)) + jid
            + struct.pack(">Q", epoch)
            + struct.pack(">Q", incarnation))
    return HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None,
                info=info).derive(job_key)


def make_nonce(step: int, shard_index: int) -> bytes:
    """Deterministic nonce: step (8B BE) || shard_index (4B BE) = 12 bytes.

    Safe ONLY because the key is per-incarnation (invariant 2 above): a
    repeated (step, shard_index) can occur only across incarnations, which
    use distinct keys.
    """
    if step < 0 or shard_index < 0:
        raise ValueError("step and shard_index must be non-negative")
    return struct.pack(">Q", step) + struct.pack(">I", shard_index)


def _aad(job_id: str, epoch: int, incarnation: int, step: int,
         shard_index: int) -> bytes:
    return json.dumps(
        {"j": job_id, "e": epoch, "i": incarnation, "t": step,
         "s": shard_index},
        sort_keys=True, separators=(",", ":")).encode("utf-8")


class Sealer:
    """Seals/unseals shards for exactly one incarnation of one job.

    A Sealer holds the derived incarnation key, never K_J itself; the
    coordinates it was constructed with are bound into every nonce and AAD.
    """

    def __init__(self, job_key: bytes, job_id: str, epoch: int,
                 incarnation: int, *, ablation_bare_gcm: bool = False):
        self.job_id = job_id
        self.epoch = epoch
        self.incarnation = incarnation
        self._key = derive_incarnation_key(job_key, job_id, epoch,
                                           incarnation)
        # ablation_bare_gcm exists solely for the measured GCM-vs-GCM-SIV
        # ablation (paper RQ1); it must never be used in a deployment path.
        self._aead = (AESGCM(self._key) if ablation_bare_gcm
                      else AESGCMSIV(self._key))
        self.ablation_bare_gcm = ablation_bare_gcm

    def seal(self, step: int, shard_index: int, plaintext: bytes) -> bytes:
        """Phase-two sealing of one shard (Algorithm 1, seal line).

        Raises ShardTooLarge above AEAD_MAX_SHARD_BYTES. This is the
        chokepoint every sealing path passes through, the worker processes
        of sealpool.py included, since they seal through a Sealer of their
        own.
        """
        check_shard_size(step, shard_index, len(plaintext))
        nonce = make_nonce(step, shard_index)
        aad = _aad(self.job_id, self.epoch, self.incarnation, step,
                   shard_index)
        return self._aead.encrypt(nonce, plaintext, aad)

    def unseal(self, step: int, shard_index: int, ciphertext: bytes) -> bytes:
        """Verify-and-decrypt one shard. Raises InvalidTag on any mismatch
        of content OR coordinates (the AAD binds both), and ShardTooLarge
        if the ciphertext is larger than one invocation accepts.

        Recovery cannot reach the size refusal in practice, because it
        checks each shard's digest against the anchored manifest before
        decrypting anything, and no oversized shard could have been sealed
        in the first place. The check is here so that the two directions
        stay symmetric and no caller sees a dependency's OverflowError.
        """
        check_shard_size(step, shard_index, len(ciphertext), "ciphertext")
        nonce = make_nonce(step, shard_index)
        aad = _aad(self.job_id, self.epoch, self.incarnation, step,
                   shard_index)
        return self._aead.decrypt(nonce, ciphertext, aad)
