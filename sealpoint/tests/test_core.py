"""pytest suite for the SealPoint security core.

Run:  python -m pytest sealpoint/tests/test_core.py -v    (from SealPoint/)

Every test exists to prove a claim the PAPER makes, not merely to exercise a
code path. Test classes are grouped by the security goal of
``sections/06_security_analysis.tex``:

  TestG1KeySchedule            G1, the per-incarnation HKDF derivation
  TestG1SealingCoordinateBinding
                               G1/G2, the AAD coordinate binding
  TestG1NonceReuseAcrossIncarnations
                               G1, THE nonce-reuse argument of
                               sections/04_design_pipeline.tex
  TestG2Manifest               G2, digests, Merkle root, canonical manifest
  TestG3G4Anchor               G3/G4, append-only ledger, receipts, prefixes
  TestAlgorithm2HonestPath     Algorithm 2 (sections/05_design_recovery.tex)
  TestG2RecoveryRefusals       G2 integrity/set-completeness refusals
  TestG3FiveCaseAnalysis       the five-case rollback argument of §6.3;
                               cases (i)--(iv) are mechanised here and case
                               (v) is the disclosed writer-authority premise

The companion ``smoke_test.py`` is the API reference for building
environments; it stays as-is and is not imported here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass

import pytest
from cryptography.exceptions import InvalidTag

from sealpoint.anchor import (AdmissionRecord, CommitRecord, LocalFileAnchor,
                              Receipt, latest_commit, latest_epoch)
from sealpoint.crypto import (KEY_BYTES, NONCE_BYTES, Sealer,
                              derive_incarnation_key, make_nonce)
from sealpoint.manifest import (Manifest, ShardEntry, merkle_root,
                                shard_digest)
from sealpoint.pipeline import commit
from sealpoint.recovery import RecoveredState, RollbackRefused, recover
from sealpoint.store import LocalDirStore

JOB = "job-sealpoint-pytest"
K_J = bytes(range(32))                       # stands for the KMS-released K_J
PINNED_IDENTITY = b"pinned-ledger-identity-key-00000"
OTHER_IDENTITY = b"WRONG-identity-key-xxxxxxxxxxxxx"


# --------------------------------------------------------------------------
# fixtures and helpers (no manual tempdir juggling: everything hangs off
# pytest's tmp_path)
# --------------------------------------------------------------------------

@dataclass
class Env:
    """One job's world: an object store the adversary owns and an anchor it
    does not."""
    store: LocalDirStore
    anchor: LocalFileAnchor
    ledger_path: str

    def admit(self, membership=("w0", "w1")) -> RecoveredState:
        """Algorithm 2 as the recovering group runs it."""
        return recover(K_J, JOB, membership, tuple(f"att-{w}" for w in
                                                   membership),
                       self.anchor, self.store)

    def ledger_records(self) -> list[dict]:
        """Read the ledger file directly -- the harness/tests stand outside
        the anchor, as the operator does."""
        with open(self.ledger_path, "rb") as f:
            return [json.loads(ln.decode("utf-8"))
                    for ln in f.read().split(b"\n") if ln]

    def shard_path(self, incarnation: int, step: int, index: int) -> str:
        return os.path.join(
            self.store.root,
            f"{JOB}__i{incarnation}__t{step}__shard{index}.sealed")


def make_env(root, ledger_name="ledger.jsonl",
             identity=PINNED_IDENTITY) -> Env:
    os.makedirs(root, exist_ok=True)
    ledger_path = os.path.join(root, ledger_name)
    return Env(store=LocalDirStore(os.path.join(root, "bucket")),
               anchor=LocalFileAnchor(ledger_path, identity),
               ledger_path=ledger_path)


@pytest.fixture
def env(tmp_path) -> Env:
    return make_env(str(tmp_path / "env"))


@pytest.fixture
def committed_env(env) -> tuple[Env, object]:
    """Bootstrap incarnation 0 with one anchored commit at step 100."""
    sealer0 = Sealer(K_J, JOB, epoch=0, incarnation=0)
    result = commit(sealer0, env.store, env.anchor, step=100,
                    shards=[b"weights-shard-0@100", b"weights-shard-1@100"],
                    layout={"world_size": 2})
    assert result.committed
    return env, result


class PinnedVerifierAnchor(LocalFileAnchor):
    """The worker's view of a REDIRECTED ledger (paper §5, §6.3 case iii).

    Appends go to whatever ledger the host pointed the worker at; receipt
    verification uses the service identity pinned in the measured image.
    Same pattern as smoke_test.py check 6.
    """

    def __init__(self, inner: LocalFileAnchor, pinned_key: bytes):
        self._inner = inner
        self._path = inner._path
        self._key = pinned_key

    def append(self, record):
        return self._inner.append(record)


# ==========================================================================
# G1 -- the key schedule (sections/04_design_pipeline.tex, §6.1)
# ==========================================================================

class TestG1KeySchedule:
    """K_iota = HKDF(K_J, J || e || iota): distinct per incarnation, so no
    two incarnations ever share a sealing key."""

    def test_derivation_is_deterministic_for_equal_coordinates(self):
        a = derive_incarnation_key(K_J, JOB, 3, 7)
        b = derive_incarnation_key(K_J, JOB, 3, 7)
        assert a == b
        assert len(a) == KEY_BYTES == 32

    def test_derivation_differs_on_every_single_field_change(self):
        base = derive_incarnation_key(K_J, JOB, 3, 7)
        assert derive_incarnation_key(K_J, JOB + "x", 3, 7) != base
        assert derive_incarnation_key(K_J, JOB, 4, 7) != base
        assert derive_incarnation_key(K_J, JOB, 3, 8) != base
        assert derive_incarnation_key(bytes(32), JOB, 3, 7) != base

    def test_length_prefixed_job_id_makes_the_encoding_injective(self):
        """(job_id, epoch) pairs that would collide under naive
        concatenation must not collide: the derivation length-prefixes J."""
        a = derive_incarnation_key(K_J, "ab", 3, 7)
        b = derive_incarnation_key(K_J, "a", 3, 7)
        c = derive_incarnation_key(K_J, "abc", 3, 7)
        assert len({a, b, c}) == 3

    def test_rejects_job_key_that_is_not_32_bytes(self):
        for bad in (b"", bytes(16), bytes(31), bytes(33), bytes(64)):
            with pytest.raises(ValueError):
                derive_incarnation_key(bad, JOB, 0, 0)

    def test_rejects_negative_epoch_or_incarnation(self):
        with pytest.raises(ValueError):
            derive_incarnation_key(K_J, JOB, -1, 0)
        with pytest.raises(ValueError):
            derive_incarnation_key(K_J, JOB, 0, -1)

    def test_sealer_defaults_to_misuse_resistant_gcm_siv_not_bare_gcm(self):
        """Paper invariant: sealing is AES-256-GCM-SIV; bare GCM exists only
        behind the RQ1 ablation flag and must never be the default."""
        from cryptography.hazmat.primitives.ciphers.aead import (AESGCM,
                                                                 AESGCMSIV)
        s = Sealer(K_J, JOB, 0, 0)
        assert s.ablation_bare_gcm is False
        assert isinstance(s._aead, AESGCMSIV)
        assert isinstance(Sealer(K_J, JOB, 0, 0, ablation_bare_gcm=True)._aead,
                          AESGCM)


class TestG1Nonce:
    """nonce = step (8B BE) || shard_index (4B BE); injective over the pair
    (sections/04_design_pipeline.tex, crypto.py invariant 3)."""

    def test_nonce_is_twelve_bytes_and_deterministic(self):
        n = make_nonce(5, 2)
        assert len(n) == NONCE_BYTES == 12
        assert n == make_nonce(5, 2)

    def test_nonce_is_injective_over_step_and_shard_index(self):
        assert make_nonce(0, 0) != make_nonce(1, 0)
        assert make_nonce(0, 0) != make_nonce(0, 1)
        assert make_nonce(1, 0) != make_nonce(0, 1)

    def test_nonce_is_injective_over_a_grid_of_coordinates(self):
        grid = {make_nonce(t, s) for t in range(0, 40) for s in range(0, 40)}
        assert len(grid) == 40 * 40

    def test_nonce_encoding_is_big_endian_step_then_shard(self):
        assert make_nonce(1, 1) == b"\x00" * 7 + b"\x01" + b"\x00" * 3 + b"\x01"

    def test_rejects_negative_coordinates(self):
        with pytest.raises(ValueError):
            make_nonce(-1, 0)
        with pytest.raises(ValueError):
            make_nonce(0, -1)


class TestG1SealingCoordinateBinding:
    """The AAD binds (job_id, epoch, incarnation, step, shard_index): a
    ciphertext presented at any other coordinate fails authentication before
    any Merkle check (crypto.py invariant 4, paper §6.2)."""

    PT = b"optimizer-moment-bytes"

    def test_seal_unseal_roundtrip(self):
        s = Sealer(K_J, JOB, 2, 5)
        c = s.seal(11, 3, self.PT)
        assert c != self.PT
        assert s.unseal(11, 3, c) == self.PT

    def test_unseal_fails_at_the_wrong_step(self):
        s = Sealer(K_J, JOB, 2, 5)
        c = s.seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            s.unseal(12, 3, c)

    def test_unseal_fails_at_the_wrong_shard_index(self):
        s = Sealer(K_J, JOB, 2, 5)
        c = s.seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            s.unseal(11, 4, c)

    def test_unseal_fails_under_a_different_epochs_sealer(self):
        c = Sealer(K_J, JOB, 2, 5).seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            Sealer(K_J, JOB, 3, 5).unseal(11, 3, c)

    def test_unseal_fails_under_a_different_incarnations_sealer(self):
        c = Sealer(K_J, JOB, 2, 5).seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            Sealer(K_J, JOB, 2, 6).unseal(11, 3, c)

    def test_unseal_fails_under_a_different_jobs_sealer(self):
        c = Sealer(K_J, JOB, 2, 5).seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            Sealer(K_J, JOB + "-other", 2, 5).unseal(11, 3, c)

    def test_unseal_fails_after_any_single_bit_ciphertext_flip(self):
        """Exhaustive over every bit of a short ciphertext."""
        s = Sealer(K_J, JOB, 2, 5)
        c = s.seal(11, 3, b"shard-bytes")
        assert len(c) > 16
        for byte_i in range(len(c)):
            for bit in range(8):
                mutated = bytearray(c)
                mutated[byte_i] ^= 1 << bit
                with pytest.raises(InvalidTag):
                    s.unseal(11, 3, bytes(mutated))

    def test_unseal_fails_on_truncation(self):
        s = Sealer(K_J, JOB, 2, 5)
        c = s.seal(11, 3, self.PT)
        with pytest.raises(InvalidTag):
            s.unseal(11, 3, c[:-1])


class TestG1NonceReuseAcrossIncarnations:
    """THE argument of sections/04_design_pipeline.tex ("The per-incarnation
    derivation is not decoration") and §6.1: a crash between upload and
    anchoring forces re-execution of the same (step, shard) coordinates with
    a DIFFERENT plaintext, which under a long-lived key would repeat a
    (key, nonce) pair. The incarnation derivation makes every recovery a
    fresh key, so the pair never repeats."""

    def test_crash_forced_reexecution_of_same_step_seals_under_a_fresh_key(
            self):
        step, shard = 4242, 0
        # incarnation i: the pre-crash execution, sealed and uploaded but
        # never anchored -- the adversary declines to delete it.
        pre_crash = Sealer(K_J, JOB, epoch=1, incarnation=7)
        c_pre = pre_crash.seal(step, shard, b"weights-from-first-execution")
        # incarnation i+1: recovery advanced the incarnation; re-execution is
        # NOT bitwise deterministic, so the plaintext differs.
        post_crash = Sealer(K_J, JOB, epoch=1, incarnation=8)
        c_post = post_crash.seal(step, shard, b"weights-from-RE-execution!!!")

        # same nonce -- that is the whole point of the argument
        assert make_nonce(step, shard) == make_nonce(step, shard)
        # ...but different keys
        assert (derive_incarnation_key(K_J, JOB, 1, 7)
                != derive_incarnation_key(K_J, JOB, 1, 8))
        assert c_pre != c_post
        # neither ciphertext unseals under the other incarnation's key
        with pytest.raises(InvalidTag):
            post_crash.unseal(step, shard, c_pre)
        with pytest.raises(InvalidTag):
            pre_crash.unseal(step, shard, c_post)

    def test_counterfactual_long_lived_key_would_repeat_the_key_nonce_pair(
            self):
        """The counterfactual the paper states: with ONE key across the
        crash, the same (key, nonce) seals two distinct plaintexts. Under
        bare GCM (the ablation mode) that yields the keystream XOR outright.
        This test documents the attack SealPoint's key schedule prevents."""
        long_lived = Sealer(K_J, JOB, epoch=1, incarnation=7,
                            ablation_bare_gcm=True)
        p1 = b"weights-from-first-exec"
        p2 = b"weights-from-re-exec!!!"
        assert len(p1) == len(p2)
        c1 = long_lived.seal(4242, 0, p1)
        c2 = long_lived.seal(4242, 0, p2)
        xor = bytes(a ^ b for a, b in zip(c1[:len(p1)], c2[:len(p2)]))
        assert xor == bytes(a ^ b for a, b in zip(p1, p2))  # plaintext XOR
        # SealPoint's actual schedule denies the adversary this pair:
        fresh = Sealer(K_J, JOB, epoch=1, incarnation=8)
        c2_sealpoint = fresh.seal(4242, 0, p2)
        c1_sealpoint = Sealer(K_J, JOB, 1, 7).seal(4242, 0, p1)
        assert (bytes(a ^ b for a, b in
                      zip(c1_sealpoint[:len(p1)], c2_sealpoint[:len(p2)]))
                != bytes(a ^ b for a, b in zip(p1, p2)))

    def test_recovery_hands_the_new_incarnation_an_unused_sealing_key(
            self, committed_env):
        """End-to-end form of the same claim: the sealer recovery returns
        never equals the sealer that sealed the committed checkpoint."""
        env, first = committed_env
        old = Sealer(K_J, JOB, epoch=0, incarnation=0)
        state = env.admit()
        probe = (777, 0)
        assert old.seal(*probe, b"probe") != state.new_sealer.seal(*probe,
                                                                   b"probe")
        assert (state.incarnation, state.new_epoch) != (old.incarnation,
                                                        old.epoch)


# ==========================================================================
# G2 -- manifest, digests, Merkle root
# (sections/04_design_pipeline.tex "The Manifest and the Commit Point")
# ==========================================================================

def _leaf(d: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + d).digest()


def _node(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


class TestG2Manifest:

    def test_shard_digest_is_sha256_of_the_ciphertext(self):
        c = Sealer(K_J, JOB, 0, 0).seal(1, 0, b"payload")
        assert shard_digest(c) == hashlib.sha256(c).digest()
        assert len(shard_digest(c)) == 32

    def test_merkle_root_is_deterministic(self):
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(4)]
        assert merkle_root(ds) == merkle_root(list(ds))

    def test_merkle_root_changes_when_any_single_digest_changes(self):
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(5)]
        base = merkle_root(ds)
        for i in range(len(ds)):
            mutated = list(ds)
            mutated[i] = hashlib.sha256(b"tampered" + bytes([i])).digest()
            assert merkle_root(mutated) != base

    def test_merkle_root_changes_when_digests_are_reordered(self):
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(4)]
        assert merkle_root([ds[1], ds[0], ds[2], ds[3]]) != merkle_root(ds)
        assert merkle_root(list(reversed(ds))) != merkle_root(ds)

    def test_merkle_root_raises_on_empty_shard_list(self):
        with pytest.raises(ValueError):
            merkle_root([])

    @pytest.mark.parametrize("n", [1, 2, 3, 5])
    def test_merkle_root_known_answer_including_odd_node_promotion(self, n):
        """Hand-written expected trees (not a re-implementation of the
        loop): the odd node is PROMOTED unpaired, never duplicated."""
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(n)]
        lv = [_leaf(d) for d in ds]
        expected = {
            1: lambda: lv[0],
            2: lambda: _node(lv[0], lv[1]),
            3: lambda: _node(_node(lv[0], lv[1]), lv[2]),
            5: lambda: _node(_node(_node(lv[0], lv[1]), _node(lv[2], lv[3])),
                             lv[4]),
        }[n]()
        assert merkle_root(ds) == expected

    def test_odd_promotion_is_not_duplication_cve_2012_2459_style(self):
        """Duplicating the last leaf (the Bitcoin-style construction) would
        make a 3-shard set collide with a 4-shard set; promotion does not."""
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(3)]
        assert merkle_root(ds) != merkle_root(ds + [ds[-1]])

    def test_leaf_and_node_domain_separation(self):
        """An internal node must not be presentable as a leaf digest."""
        ds = [hashlib.sha256(bytes([i])).digest() for i in range(2)]
        internal = _node(_leaf(ds[0]), _leaf(ds[1]))
        assert merkle_root(ds) == internal
        # presenting that node as a single-shard set yields a different root
        assert merkle_root([internal]) != internal

    # -- canonical serialization -------------------------------------------

    @staticmethod
    def _manifest(n=3, **over) -> Manifest:
        s = Sealer(K_J, JOB, 0, 0)
        entries = []
        for i in range(n):
            c = s.seal(9, i, b"shard-%d" % i)
            entries.append(ShardEntry(name=f"{JOB}/i0/t9/shard{i}.sealed",
                                      index=i, size=len(c),
                                      digest_hex=shard_digest(c).hex()))
        kw = dict(job_id=JOB, epoch=0, step=9, seal_incarnation=0,
                  shards=tuple(entries), layout={"world_size": n})
        kw.update(over)
        return Manifest(**kw)

    def test_manifest_digest_is_stable_across_serialization_roundtrip(self):
        m = self._manifest()
        m2 = Manifest.from_canonical_bytes(m.canonical_bytes())
        assert m2.digest() == m.digest()
        assert m2.canonical_bytes() == m.canonical_bytes()
        assert m.digest() == hashlib.sha256(m.canonical_bytes()).digest()

    def test_from_canonical_bytes_roundtrips_equal(self):
        m = self._manifest()
        assert Manifest.from_canonical_bytes(m.canonical_bytes()) == m

    def test_manifest_root_hex_matches_merkle_root_over_its_shards(self):
        m = self._manifest()
        assert m.root_hex() == merkle_root(
            [bytes.fromhex(s.digest_hex) for s in m.shards]).hex()

    def test_from_canonical_bytes_refuses_root_disagreeing_with_shards(self):
        """The fail-closed internal-consistency check: a manifest whose
        recorded root does not cover its own shard list is refused."""
        obj = json.loads(self._manifest().canonical_bytes())
        obj["merkle_root"] = hashlib.sha256(b"forged").hexdigest()
        raw = json.dumps(obj, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        with pytest.raises(ValueError, match="merkle_root"):
            Manifest.from_canonical_bytes(raw)

    def test_from_canonical_bytes_refuses_a_swapped_shard_digest(self):
        obj = json.loads(self._manifest().canonical_bytes())
        obj["shards"][1]["digest"] = obj["shards"][0]["digest"]
        raw = json.dumps(obj, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        with pytest.raises(ValueError, match="merkle_root"):
            Manifest.from_canonical_bytes(raw)

    def test_from_canonical_bytes_refuses_a_dropped_shard(self):
        obj = json.loads(self._manifest().canonical_bytes())
        obj["shards"] = obj["shards"][:-1]
        raw = json.dumps(obj, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        with pytest.raises(ValueError, match="merkle_root"):
            Manifest.from_canonical_bytes(raw)

    def test_manifest_carries_seal_incarnation_for_the_unsealing_key(self):
        """The spec gap the implementation surfaced: the commit record is
        (H(M), t, e) only, so iota_seal must travel in the manifest and be
        bound by H(M)."""
        m = self._manifest(seal_incarnation=13)
        assert m.seal_incarnation == 13
        assert (Manifest.from_canonical_bytes(
            m.canonical_bytes()).seal_incarnation == 13)
        assert m.digest() != self._manifest(seal_incarnation=14).digest()

    def test_shards_declared_out_of_index_order_fail_closed(self):
        """root_hex() hashes the DECLARED order while canonical_bytes()
        serializes sorted by index, so a manifest built out of order cannot
        round-trip -- it is refused rather than silently reinterpreted."""
        m = self._manifest()
        scrambled = Manifest(job_id=m.job_id, epoch=m.epoch, step=m.step,
                             seal_incarnation=m.seal_incarnation,
                             shards=(m.shards[1], m.shards[0], m.shards[2]),
                             layout=m.layout)
        with pytest.raises(ValueError, match="merkle_root"):
            Manifest.from_canonical_bytes(scrambled.canonical_bytes())


# ==========================================================================
# G3 / G4 -- the append-only anchor (sections/05_design_recovery.tex)
# ==========================================================================

class TestG3G4Anchor:

    def test_append_returns_increasing_indices_and_verifiable_receipts(
            self, env):
        receipts = []
        for t in range(4):
            r = env.anchor.append(CommitRecord(
                manifest_digest_hex=hashlib.sha256(bytes([t])).hexdigest(),
                step=t, epoch=0))
            receipts.append(r)
        assert [r.index for r in receipts] == [0, 1, 2, 3]
        assert all(env.anchor.verify_receipt(r) for r in receipts)
        assert len({r.head_hex for r in receipts}) == 4  # chained heads

    def test_receipt_does_not_verify_under_a_different_identity_key(
            self, env):
        """Pinned-identity check: the same ledger bytes read by an anchor
        holding another service identity yields no valid receipt."""
        r = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 0, "ch00"))
        assert env.anchor.verify_receipt(r)
        impostor = LocalFileAnchor(env.ledger_path, OTHER_IDENTITY)
        assert impostor.verify_receipt(r) is False

    def test_receipt_with_tampered_head_fails_verification(self, env):
        r = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 0, "ch00"))
        bad = Receipt(index=r.index,
                      head_hex=hashlib.sha256(b"other").hexdigest(),
                      mac_hex=r.mac_hex)
        assert env.anchor.verify_receipt(bad) is False

    def test_receipt_with_tampered_mac_fails_verification(self, env):
        r = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 0, "ch00"))
        flipped = ("0" if r.mac_hex[0] != "0" else "1") + r.mac_hex[1:]
        assert env.anchor.verify_receipt(
            Receipt(r.index, r.head_hex, flipped)) is False

    def test_receipt_for_an_index_beyond_the_ledger_fails(self, env):
        r = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 0, "ch00"))
        assert env.anchor.verify_receipt(
            Receipt(r.index + 5, r.head_hex, r.mac_hex)) is False

    def test_proven_prefix_is_exactly_the_prefix_up_to_the_receipt(self, env):
        receipts = []
        for t in range(5):
            receipts.append(env.anchor.append(CommitRecord(
                hashlib.sha256(bytes([t])).hexdigest(), step=t, epoch=0)))
        for k, r in enumerate(receipts):
            prefix = env.anchor.proven_prefix(r)
            assert len(prefix) == k + 1
            assert [e["index"] for e in prefix] == list(range(k + 1))
            assert [e["record"]["step"] for e in prefix] == list(range(k + 1))

    def test_proven_prefix_of_an_old_receipt_excludes_later_records(
            self, env):
        """The property Algorithm 2 relies on: a receipt proves a prefix,
        and later appends are outside it."""
        old = env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=0))
        prefix = env.anchor.proven_prefix(old)
        assert len(prefix) == 1
        assert latest_commit(prefix)["step"] == 1

    def test_latest_commit_returns_the_newest_commit_record(self, env):
        env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 1, "ch01"))
        r = env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=1))
        prefix = env.anchor.proven_prefix(r)
        rec = latest_commit(prefix)
        assert rec["step"] == 2 and rec["manifest_digest"] == "bb" * 32

    def test_latest_commit_returns_none_when_there_is_no_commit(self, env):
        r = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 0, "ch00"))
        assert latest_commit(env.anchor.proven_prefix(r)) is None
        assert latest_commit([]) is None

    def test_latest_epoch_returns_the_maximum_epoch_present(self, env):
        env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 3, "ch03"))
        r = env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=1))
        assert latest_epoch(env.anchor.proven_prefix(r)) == 3

    def test_latest_epoch_is_minus_one_on_an_empty_prefix(self):
        assert latest_epoch([]) == -1

    def test_ledger_is_append_only_in_the_test_double(self, env):
        """Records already written are never rewritten by later appends."""
        env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        before = env.ledger_records()
        env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=0))
        after = env.ledger_records()
        assert after[:len(before)] == before and len(after) == len(before) + 1


# ==========================================================================
# Algorithm 2 -- the honest path (sections/05_design_recovery.tex)
# ==========================================================================

class TestAlgorithm2HonestPath:

    def test_commit_then_recover_returns_the_exact_plaintext_shards(
            self, committed_env):
        env, _ = committed_env
        state = env.admit()
        assert state.shards == [b"weights-shard-0@100",
                                b"weights-shard-1@100"]
        assert state.step == 100
        assert state.old_epoch == 0
        assert state.layout == {"world_size": 2}

    def test_commit_records_the_anchored_digest_of_the_uploaded_manifest(
            self, committed_env):
        env, result = committed_env
        raw = env.store.get(
            f"{JOB}/manifests/{result.manifest_digest_hex}.manifest")
        assert hashlib.sha256(raw).hexdigest() == result.manifest_digest_hex
        rec = latest_commit(env.ledger_records())
        assert rec["manifest_digest"] == result.manifest_digest_hex
        assert rec["step"] == 100 and rec["epoch"] == 0

    def test_incarnation_equals_the_admission_receipts_ledger_index(
            self, committed_env):
        """'iota <- n': the incarnation number IS the ledger index of the
        admission record (paper §5.2)."""
        env, _ = committed_env
        state = env.admit()
        records = env.ledger_records()
        assert records[-1]["record"]["type"] == "admission"
        assert records[-1]["index"] == state.incarnation
        assert state.new_sealer.incarnation == state.incarnation

    def test_new_epoch_is_the_successor_of_the_prior_maximum_epoch(
            self, committed_env):
        env, _ = committed_env
        prior = latest_epoch(env.ledger_records())
        state = env.admit()
        assert state.new_epoch == prior + 1
        assert state.new_sealer.epoch == state.new_epoch
        # and it advances again on the next recovery
        state2 = env.admit()
        assert state2.new_epoch == state.new_epoch + 1
        assert state2.incarnation > state.incarnation

    def test_new_sealer_key_is_hkdf_of_new_epoch_and_incarnation(
            self, committed_env):
        """GCM-SIV is deterministic, so equal ciphertext at equal
        coordinates witnesses an equal key."""
        env, _ = committed_env
        state = env.admit()
        expected = Sealer(K_J, JOB, state.new_epoch, state.incarnation)
        probe = (5, 0)
        assert state.new_sealer.seal(*probe, b"p") == expected.seal(*probe,
                                                                   b"p")

    def test_unsealing_key_comes_from_the_verified_manifest_coordinates(
            self, committed_env):
        """The two key lineages never mix: the committed checkpoint is read
        under the OLD (epoch, iota_seal) from the manifest."""
        env, result = committed_env
        raw = env.store.get(
            f"{JOB}/manifests/{result.manifest_digest_hex}.manifest")
        m = Manifest.from_canonical_bytes(raw)
        assert (m.epoch, m.seal_incarnation) == (0, 0)
        state = env.admit()
        assert state.old_epoch == m.epoch != state.new_epoch

    def test_successive_incarnations_chain_commit_recover_commit(self, env):
        """Multi-incarnation lifetime: every recovery advances (e, iota) and
        the newest anchored commit is the one recovered."""
        sealer = Sealer(K_J, JOB, 0, 0)
        assert commit(sealer, env.store, env.anchor, 10,
                      [b"a0", b"a1"]).committed
        seen = []
        for step, payload in ((20, b"b"), (30, b"c"), (40, b"d")):
            state = env.admit()
            seen.append((state.step, state.incarnation, state.new_epoch))
            assert commit(state.new_sealer, env.store, env.anchor, step,
                          [payload + b"0", payload + b"1"]).committed
        assert [s[0] for s in seen] == [10, 20, 30]
        assert [s[1] for s in seen] == sorted({s[1] for s in seen})
        final = env.admit()
        assert final.step == 40 and final.shards == [b"d0", b"d1"]

    def test_recovery_at_a_different_world_size_returns_the_layout(
            self, env):
        """Recovery hands back the layout DCP needs for re-sharding at |W|;
        membership size need not match the committing group's."""
        sealer = Sealer(K_J, JOB, 0, 0)
        commit(sealer, env.store, env.anchor, 1, [b"s0", b"s1", b"s2"],
               layout={"world_size": 3})
        state = env.admit(membership=("w0", "w1", "w2", "w3"))
        assert state.layout == {"world_size": 3}
        assert len(state.shards) == 3

    def test_commit_reports_failure_when_the_receipt_does_not_verify(
            self, env):
        """Algorithm 1's else-branch never credits an unverified receipt.

        The append may exist service-side; the client outcome remains
        indeterminate rather than durable.
        """
        class BadReceiptAnchor(LocalFileAnchor):
            def verify_receipt(self, receipt):
                return False

        anchor = BadReceiptAnchor(env.ledger_path, PINNED_IDENTITY)
        result = commit(Sealer(K_J, JOB, 0, 0), env.store, anchor, 1,
                        [b"s0"])
        assert result.committed is False
        assert result.receipt is None and result.manifest_name is None


# ==========================================================================
# G2 -- the refusal predicate (paper §6.2)
# ==========================================================================

class TestG2RecoveryRefusals:

    def test_refuses_an_empty_receipt_proven_history(self, committed_env):
        env, _ = committed_env

        class EmptyPrefixAnchor(LocalFileAnchor):
            def proven_prefix(self, receipt):
                return []

        anchor = EmptyPrefixAnchor(env.ledger_path, PINNED_IDENTITY)
        with pytest.raises(RollbackRefused, match="empty history"):
            recover(K_J, JOB, ("w0",), ("att0",), anchor, env.store)

    def test_refuses_when_no_commit_is_anchored(self, env):
        with pytest.raises(RollbackRefused, match="no anchored commit"):
            env.admit()

    def test_refuses_when_the_anchored_manifest_is_missing_from_the_store(
            self, committed_env):
        env, result = committed_env
        os.remove(os.path.join(
            env.store.root,
            f"{JOB}__manifests__{result.manifest_digest_hex}.manifest"))
        with pytest.raises(RollbackRefused, match="manifest missing"):
            env.admit()

    def test_refuses_a_shard_substituted_from_another_commit(self, env):
        """A shard from a different commit carries a tag that verifies under
        its own coordinates, but its digest is not in this manifest."""
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 1,
               [b"old0", b"old1"])
        state = env.admit()
        commit(state.new_sealer, env.store, env.anchor, 2, [b"new0", b"new1"])
        foreign = env.store.get(f"{JOB}/i0/t1/shard0.sealed")
        env.store.put(f"{JOB}/i{state.incarnation}/t2/shard0.sealed", foreign)
        with pytest.raises(RollbackRefused, match="digest mismatch"):
            env.admit()

    def test_refuses_a_missing_shard(self, committed_env):
        env, _ = committed_env
        os.remove(env.shard_path(0, 100, 1))
        with pytest.raises(RollbackRefused, match="shard missing"):
            env.admit()

    def test_refuses_a_modified_ciphertext(self, committed_env):
        env, _ = committed_env
        name = f"{JOB}/i0/t100/shard1.sealed"
        c = env.store.get(name)
        env.store.put(name, c[:-1] + bytes([c[-1] ^ 1]))
        with pytest.raises(RollbackRefused, match="digest mismatch"):
            env.admit()

    def test_refuses_when_only_the_aead_tag_would_catch_the_swap(self, env):
        """Defence in depth: even if an adversary repairs the manifest's
        digests to match a foreign ciphertext, the AAD-bound tag refuses.
        Here the manifest is rebuilt around a shard sealed at the WRONG
        coordinates and re-anchored, so every hash-level check passes."""
        wrong_coords = Sealer(K_J, JOB, 0, 0).seal(999, 0, b"payload")
        name = f"{JOB}/i0/t1/shard0.sealed"
        env.store.put(name, wrong_coords)
        entry = ShardEntry(name=name, index=0, size=len(wrong_coords),
                           digest_hex=shard_digest(wrong_coords).hex())
        m = Manifest(job_id=JOB, epoch=0, step=1, seal_incarnation=0,
                     shards=(entry,), layout={})
        d_hex = m.digest().hex()
        env.store.put(f"{JOB}/manifests/{d_hex}.manifest", m.canonical_bytes())
        env.anchor.append(CommitRecord(d_hex, step=1, epoch=0))
        with pytest.raises(RollbackRefused,
                           match="failed authenticated decryption"):
            env.admit()

    def test_refuses_a_manifest_whose_fields_disagree_with_the_commit_record(
            self, env):
        """The manifest hashes correctly but claims a different step/epoch
        than the record that anchored it."""
        sealer = Sealer(K_J, JOB, 0, 0)
        c = sealer.seal(100, 0, b"payload")
        name = f"{JOB}/i0/t100/shard0.sealed"
        env.store.put(name, c)
        m = Manifest(job_id=JOB, epoch=0, step=100, seal_incarnation=0,
                     shards=(ShardEntry(name, 0, len(c),
                                        shard_digest(c).hex()),), layout={})
        d_hex = m.digest().hex()
        env.store.put(f"{JOB}/manifests/{d_hex}.manifest", m.canonical_bytes())
        # anchored at step 999 / epoch 0 while the manifest says step 100
        env.anchor.append(CommitRecord(d_hex, step=999, epoch=0))
        with pytest.raises(RollbackRefused, match="fields disagree"):
            env.admit()

    def test_refuses_a_manifest_naming_another_job(self, env):
        other = "some-other-job"
        sealer = Sealer(K_J, other, 0, 0)
        c = sealer.seal(1, 0, b"payload")
        name = f"{other}/i0/t1/shard0.sealed"
        env.store.put(name, c)
        m = Manifest(job_id=other, epoch=0, step=1, seal_incarnation=0,
                     shards=(ShardEntry(name, 0, len(c),
                                        shard_digest(c).hex()),), layout={})
        d_hex = m.digest().hex()
        # stored where OUR job's recovery will look for it
        env.store.put(f"{JOB}/manifests/{d_hex}.manifest", m.canonical_bytes())
        env.anchor.append(CommitRecord(d_hex, step=1, epoch=0))
        with pytest.raises(RollbackRefused, match="fields disagree"):
            env.admit()

    def test_refuses_an_internally_inconsistent_manifest(self, env):
        """A manifest whose recorded root does not cover its shard list is
        refused even though it hashes to the anchored digest."""
        c = Sealer(K_J, JOB, 0, 0).seal(1, 0, b"payload")
        name = f"{JOB}/i0/t1/shard0.sealed"
        env.store.put(name, c)
        m = Manifest(job_id=JOB, epoch=0, step=1, seal_incarnation=0,
                     shards=(ShardEntry(name, 0, len(c),
                                        shard_digest(c).hex()),), layout={})
        obj = json.loads(m.canonical_bytes())
        obj["merkle_root"] = hashlib.sha256(b"forged").hexdigest()
        raw = json.dumps(obj, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        d_hex = hashlib.sha256(raw).hexdigest()
        env.store.put(f"{JOB}/manifests/{d_hex}.manifest", raw)
        env.anchor.append(CommitRecord(d_hex, step=1, epoch=0))
        with pytest.raises(RollbackRefused, match="internally inconsistent"):
            env.admit()

    def test_refuses_a_manifest_sealed_by_the_wrong_incarnation(self, env):
        """seal_incarnation is the authenticated source of the unsealing
        key; a manifest that lies about it cannot be decrypted."""
        c = Sealer(K_J, JOB, 0, 0).seal(1, 0, b"payload")
        name = f"{JOB}/i0/t1/shard0.sealed"
        env.store.put(name, c)
        m = Manifest(job_id=JOB, epoch=0, step=1, seal_incarnation=44,
                     shards=(ShardEntry(name, 0, len(c),
                                        shard_digest(c).hex()),), layout={})
        d_hex = m.digest().hex()
        env.store.put(f"{JOB}/manifests/{d_hex}.manifest", m.canonical_bytes())
        env.anchor.append(CommitRecord(d_hex, step=1, epoch=0))
        with pytest.raises(RollbackRefused,
                           match="failed authenticated decryption"):
            env.admit()


# ==========================================================================
# G3 -- the five-case rollback analysis of sections/A_06_security_analysis.tex
# ==========================================================================

class TestG3FiveCaseAnalysis:
    """§6.3: an adversary seeking acceptance of an older checkpoint must
    accomplish one of five things.

      (i)   exhibit an older manifest with the same digest
      (ii)  pass off a stale ledger view as current
      (iii) redirect the group to a cloned ledger whose head is old
      (iv)  fork the true ledger
      (v)   append a fresh record naming an old genuine manifest

    Case (i) is tested as its computational analogue: the implementation
    refuses any manifest whose bytes do not hash to the anchored digest, so
    acceptance would REQUIRE the collision the paper excludes.

    Case (ii) is where the implementation and the paper diverge -- see the
    xfail below.

    Case (iv) is an assumption (append-only ledger), not a mechanism; the
    only mechanised part is that rewriting history invalidates outstanding
    receipts, which is what the test double can show.

    Case (v) is excluded only under the paper's explicit job-authorised-writer
    premise. The CCF application does not yet enforce that role, so this suite
    does not misrepresent it as a tested refusal.
    """

    # -- case (i) -----------------------------------------------------------

    def test_case_i_manifest_not_hashing_to_the_anchored_digest_is_refused(
            self, env):
        """The operator restores the previous commit's manifest bytes over
        the anchored one (smoke check 2, generalised)."""
        first = commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100,
                       [b"old0", b"old1"])
        state = env.admit()
        second = commit(state.new_sealer, env.store, env.anchor, 200,
                        [b"new0", b"new1"])
        old_bytes = env.store.get(
            f"{JOB}/manifests/{first.manifest_digest_hex}.manifest")
        env.store.put(
            f"{JOB}/manifests/{second.manifest_digest_hex}.manifest",
            old_bytes)
        with pytest.raises(RollbackRefused,
                           match="does not match anchored digest"):
            env.admit()

    def test_case_i_any_bit_of_manifest_tampering_is_refused(self, env):
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 1, [b"s0"])
        d_hex = latest_commit(env.ledger_records())["manifest_digest"]
        name = f"{JOB}/manifests/{d_hex}.manifest"
        raw = bytearray(env.store.get(name))
        raw[0] ^= 0x01
        env.store.put(name, bytes(raw))
        with pytest.raises(RollbackRefused,
                           match="does not match anchored digest"):
            env.admit()

    # -- case (ii) ---------------------------------------------------------

    def test_case_ii_an_old_receipts_prefix_cannot_contain_a_later_record(
            self, env):
        """The property the paper's case (ii) argument rests on: a stale
        receipt proves a strictly older prefix, so it cannot contain the
        recovering group's own (fresh) admission record.

        This half of the argument HOLDS. What does not hold is that
        recovery detects a receipt that is not its own -- see the next
        test."""
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100,
               [b"old0", b"old1"])
        stale = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 1, "ch01"))
        fresh = env.anchor.append(AdmissionRecord(JOB, ("w0",), ("att0",), 2, "ch02"))
        stale_prefix = env.anchor.proven_prefix(stale)
        assert len(stale_prefix) == stale.index + 1
        assert all(e["index"] != fresh.index for e in stale_prefix)
        assert fresh.index not in [e["index"] for e in stale_prefix]

    # REGRESSION GUARD. This test was written as a strict xfail and
    # documented a real vulnerability: recover() checked only that the
    # proven prefix ended in "some admission for this job", never that it
    # was the record just submitted, so a replayed receipt from an earlier
    # admission drove the group to a stale commit against an honest,
    # append-only ledger. Fixed by giving AdmissionRecord a per-recovery
    # random challenge and requiring prefix[-1] to equal exactly the
    # submitted record (anchor.py, recovery.py). Keep this test passing.
    def test_case_ii_replayed_stale_receipt_must_be_refused(self, env):
        """Paper §6.3(ii): 'the receipt is bound to the group's own fresh
        append, which no recorded stale view contains, so replay fails.'"""
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100,
               [b"old0", b"old1"])
        first = env.admit()                       # honest recovery
        commit(first.new_sealer, env.store, env.anchor, 200,
               [b"new0", b"new1"])                # newer anchored commit

        stale = _receipt_for_index(env, first.incarnation)
        assert env.anchor.verify_receipt(stale)   # a genuine, signed receipt

        with pytest.raises(RollbackRefused):
            recover(K_J, JOB, ("w0", "w1"), ("att-w0", "att-w1"),
                    _ReplayingAnchor(env.anchor, stale), env.store)

    # REGRESSION GUARD for the second consequence of the same replay. When
    # the replay succeeded, the incarnation number was taken from the
    # replayed receipt's index, so the group re-derived a sealing key an
    # earlier incarnation had already used at the same (step, shard)
    # coordinates -- reopening the (key, nonce) reuse channel that §4
    # closes. The challenge fix refuses the replay outright, which
    # subsumes the key-reuse consequence: no acceptance, no key. The
    # assertion is therefore refusal, and the key can never be reissued
    # because recovery never returns one.
    def test_case_ii_replay_must_not_reissue_a_used_incarnation_key(
            self, env):
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100,
               [b"old0", b"old1"])
        first = env.admit()
        commit(first.new_sealer, env.store, env.anchor, 200,
               [b"new0", b"new1"])
        stale = _receipt_for_index(env, first.incarnation)

        with pytest.raises(RollbackRefused):
            recover(K_J, JOB, ("w0", "w1"), ("att-w0", "att-w1"),
                    _ReplayingAnchor(env.anchor, stale), env.store)

    def test_case_ii_a_replayed_receipt_for_a_DIFFERENT_job_is_refused(
            self, env):
        """A replayed receipt whose record belongs to another job entirely
        -- refused by the same own-record check."""
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100, [b"s0"])
        foreign = env.anchor.append(
            AdmissionRecord("another-job", ("w9",), ("att9",), 1, "ch09"))
        with pytest.raises(RollbackRefused,
                           match="own admission record"):
            recover(K_J, JOB, ("w0",), ("att0",),
                    _ReplayingAnchor(env.anchor, foreign), env.store)

    def test_case_ii_concurrent_recoveries_cannot_both_claim_the_epoch(
            self, env):
        """§5.2/§6.3: the ledger serialises concurrent recoveries. A group
        whose admission lands behind another's sees the epoch it computed
        already taken and refuses rather than adopting an equivocal one."""
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100, [b"s0"])

        class RacingAnchor(LocalFileAnchor):
            """A competing partition's admission lands first."""

            def __init__(self, inner):
                self._inner = inner
                self._path = inner._path
                self._key = inner._key

            def append(self, record):
                self._inner.append(
                    AdmissionRecord(JOB, ("rival",), ("att-rival",),
                                    record.epoch, "ch-rival"))
                return self._inner.append(record)

        with pytest.raises(RollbackRefused, match="raced another recovery"):
            recover(K_J, JOB, ("w0",), ("att0",), RacingAnchor(env.anchor),
                    env.store)

    # -- case (iii) --------------------------------------------------------

    def test_case_iii_cloned_ledger_receipt_fails_the_pinned_identity_check(
            self, tmp_path):
        """The host redirects a freshly provisioned worker to a clone that
        signs with its own key; verification uses the identity pinned in the
        measured image."""
        env = make_env(str(tmp_path / "real"))
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100, [b"s0"])
        clone = LocalFileAnchor(str(tmp_path / "cloned.jsonl"),
                                OTHER_IDENTITY)
        commit(Sealer(K_J, JOB, 0, 0), env.store, clone, 100, [b"s0"])
        with pytest.raises(RollbackRefused,
                           match="pinned service identity"):
            recover(K_J, JOB, ("w0",), ("att0",),
                    PinnedVerifierAnchor(clone, PINNED_IDENTITY), env.store)

    def test_case_iii_clone_holding_a_stale_prefix_is_refused(self, tmp_path):
        """The clone is not merely a different ledger: it holds a genuine
        but STALE prefix of the true one. It still fails at the identity
        check, before any commit record is consulted."""
        env = make_env(str(tmp_path / "real"))
        first = commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100,
                       [b"old0"])
        state = env.admit()
        commit(state.new_sealer, env.store, env.anchor, 200, [b"new0"])

        clone_path = str(tmp_path / "cloned-stale.jsonl")
        with open(env.ledger_path, "rb") as src:
            lines = [ln for ln in src.read().split(b"\n") if ln]
        with open(clone_path, "wb") as dst:            # truncate to commit 1
            dst.write(lines[0] + b"\n")
        clone = LocalFileAnchor(clone_path, OTHER_IDENTITY)
        assert latest_commit(
            [json.loads(lines[0])])["step"] == 100     # stale head, step 100

        with pytest.raises(RollbackRefused,
                           match="pinned service identity"):
            recover(K_J, JOB, ("w0",), ("att0",),
                    PinnedVerifierAnchor(clone, PINNED_IDENTITY), env.store)
        assert first.manifest_digest_hex  # (the stale target of the attack)

    def test_case_iii_a_clone_that_does_hold_the_pinned_identity_is_the_true_ledger(
            self, tmp_path):
        """Control: the refusal above is caused by the identity mismatch,
        not by the wrapper. Same wrapper, pinned key on both sides, honest
        recovery succeeds -- so the test is not passing for a stale reason."""
        env = make_env(str(tmp_path / "real"))
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 100, [b"s0"])
        view = PinnedVerifierAnchor(env.anchor, PINNED_IDENTITY)
        state = recover(K_J, JOB, ("w0",), ("att0",), view, env.store)
        assert state.step == 100 and state.shards == [b"s0"]

    # -- case (iv) ---------------------------------------------------------

    def test_case_iv_rewriting_ledger_history_invalidates_outstanding_receipts(
            self, env):
        """Case (iv) (forking the ledger) is excluded by ASSUMPTION, not by
        a mechanism -- the paper prices that trust in the Discussion. What
        is mechanised is the chained head: any rewrite of an earlier record
        invalidates every receipt at or after it."""
        r0 = env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        r1 = env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=0))
        assert env.anchor.verify_receipt(r0) and env.anchor.verify_receipt(r1)

        lines = [ln for ln in open(env.ledger_path, "rb").read().split(b"\n")
                 if ln]
        obj = json.loads(lines[0])
        obj["record"]["manifest_digest"] = "cc" * 32       # fork history
        lines[0] = json.dumps(obj, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")
        with open(env.ledger_path, "wb") as f:
            f.write(b"\n".join(lines) + b"\n")

        assert env.anchor.verify_receipt(r0) is False
        assert env.anchor.verify_receipt(r1) is False

    def test_case_iv_truncating_the_ledger_invalidates_the_newest_receipts(
            self, env):
        r0 = env.anchor.append(CommitRecord("aa" * 32, step=1, epoch=0))
        r1 = env.anchor.append(CommitRecord("bb" * 32, step=2, epoch=0))
        lines = [ln for ln in open(env.ledger_path, "rb").read().split(b"\n")
                 if ln]
        with open(env.ledger_path, "wb") as f:
            f.write(lines[0] + b"\n")
        assert env.anchor.verify_receipt(r1) is False
        assert env.anchor.verify_receipt(r0) is True   # prefix still proven


# ==========================================================================
# helpers used by the case (ii) tests
# ==========================================================================

def _receipt_for_index(env: Env, index: int) -> Receipt:
    """Reconstruct the receipt the anchor issued for an earlier append.

    This is what a network adversary holds: a genuine, correctly MACed
    response it observed and can replay. Nothing secret is used beyond what
    the anchor itself already emitted for that index.
    """
    lines = [ln for ln in open(env.ledger_path, "rb").read().split(b"\n")
             if ln]
    head = env.anchor._head_at(lines, index)
    return Receipt(index=index, head_hex=head.hex(),
                   mac_hex=env.anchor._mac(index, head))


class _ReplayingAnchor(LocalFileAnchor):
    """Network adversary: the append reaches the honest ledger, but the
    RESPONSE the group sees is an older, genuine receipt."""

    def __init__(self, inner: LocalFileAnchor, stale: Receipt):
        self._inner = inner
        self._path = inner._path
        self._key = inner._key
        self._stale = stale

    def append(self, record):
        self._inner.append(record)
        return self._stale


# ==========================================================================
# G4 -- attested membership is bound to the ledger
# ==========================================================================

class TestG4AttestedMembership:

    def test_membership_and_attestation_digests_are_recorded_at_a_unique_index(
            self, committed_env):
        """§6.4: equivocating about who constituted epoch e would require
        two admission records at one index."""
        env, _ = committed_env
        env.admit(membership=("w0", "w1"))
        env.admit(membership=("w0", "w2", "w3"))
        admissions = [e for e in env.ledger_records()
                      if e["record"]["type"] == "admission"]
        assert len(admissions) == 2
        assert len({e["index"] for e in admissions}) == 2
        assert admissions[0]["record"]["membership"] == ["w0", "w1"]
        assert admissions[1]["record"]["membership"] == ["w0", "w2", "w3"]
        assert admissions[1]["record"]["attestation_digests"] == [
            "att-w0", "att-w2", "att-w3"]
        assert (admissions[0]["record"]["epoch"]
                < admissions[1]["record"]["epoch"])

    def test_each_commit_records_the_epoch_it_was_sealed_under(self, env):
        commit(Sealer(K_J, JOB, 0, 0), env.store, env.anchor, 1, [b"s0"])
        state = env.admit()
        commit(state.new_sealer, env.store, env.anchor, 2, [b"s0"])
        commits = [e["record"] for e in env.ledger_records()
                   if e["record"]["type"] == "commit"]
        assert [c["epoch"] for c in commits] == [0, state.new_epoch]

    def test_a_worker_without_the_job_key_cannot_unseal_committed_state(
            self, committed_env):
        """G4/G1 boundary: attestation gates K_J, and everything downstream
        derives from it. A wrong K_J yields a wrong incarnation key."""
        env, _ = committed_env
        wrong = bytes(range(1, 33))
        with pytest.raises(RollbackRefused,
                           match="failed authenticated decryption"):
            recover(wrong, JOB, ("w0",), ("att0",), env.anchor, env.store)


# ==========================================================================
# RQ4 comparator fairness
# (sealpoint/adversarial/harness.py, paper §8 baseline ladder rung 2)
# ==========================================================================

class TestRQ4BaselineComparatorFairness:
    """The evaluation's freshness-free baseline isolates the price of G3
    only if it differs from SealPoint in freshness ALONE. These tests guard
    that: the baseline must pass the honest path and must refuse every
    integrity attack, so that the attacks it does accept are attributable
    to the missing anchor and nothing else."""

    @staticmethod
    def _baseline(tmp_path):
        from sealpoint.adversarial.harness import FreshnessFreeBaseline
        store = LocalDirStore(str(tmp_path / "baseline-bucket"))
        return FreshnessFreeBaseline(K_J, JOB, store), store

    def test_baseline_accepts_the_honest_path(self, tmp_path):
        bl, _ = self._baseline(tmp_path)
        bl.commit(10, [b"s0", b"s1"])
        state = bl.load()
        assert state.shards == [b"s0", b"s1"] and state.step == 10

    def test_baseline_refuses_a_modified_ciphertext(self, tmp_path):
        from sealpoint.adversarial.harness import BaselineRefused
        bl, store = self._baseline(tmp_path)
        bl.commit(10, [b"s0", b"s1"])
        name = f"{JOB}/i0/t10/shard0.sealed"
        c = store.get(name)
        store.put(name, c[:-1] + bytes([c[-1] ^ 1]))
        with pytest.raises(BaselineRefused, match="digest mismatch"):
            bl.load()

    def test_baseline_refuses_a_missing_shard(self, tmp_path):
        from sealpoint.adversarial.harness import BaselineRefused
        bl, store = self._baseline(tmp_path)
        bl.commit(10, [b"s0", b"s1"])
        os.remove(os.path.join(store.root, f"{JOB}__i0__t10__shard1.sealed"))
        with pytest.raises(BaselineRefused, match="shard missing"):
            bl.load()

    def test_baseline_refuses_a_cross_commit_shard(self, tmp_path):
        from sealpoint.adversarial.harness import BaselineRefused
        bl, store = self._baseline(tmp_path)
        bl.commit(10, [b"s0", b"s1"])
        bl.commit(20, [b"t0", b"t1"])
        store.put(f"{JOB}/i0/t20/shard0.sealed",
                  store.get(f"{JOB}/i0/t10/shard0.sealed"))
        with pytest.raises(BaselineRefused, match="digest mismatch"):
            bl.load()

    def test_baseline_accepts_a_rolled_back_pointer_which_is_the_point(
            self, tmp_path):
        """The one thing it gets wrong, and the reason the comparison is
        worth making: nothing tells it the manifest is not the newest."""
        from sealpoint.adversarial.harness import FreshnessFreeBaseline
        bl, store = self._baseline(tmp_path)
        old_digest = bl.commit(10, [b"s0", b"s1"])
        bl.commit(20, [b"t0", b"t1"])
        assert bl.load().step == 20
        store.put(f"{JOB}/{FreshnessFreeBaseline.POINTER}",
                  old_digest.encode())
        assert bl.load().step == 10        # stale state, accepted silently

    def test_baseline_has_no_incarnation_to_derive_from(self, tmp_path):
        """Why the baseline loses the nonce-harvest run: with no anchor it
        has no ledger index, so its key is long-lived and a re-executed
        step repeats the (key, nonce) pair."""
        bl, store = self._baseline(tmp_path)
        c1 = bl.sealer.seal(600, 0, b"first-execution-plaintext")
        c2 = bl.sealer.seal(600, 0, b"re-execution-plaintext!!!")
        assert bl.sealer.incarnation == 0 and bl.sealer.epoch == 0
        assert c1 != c2                              # distinct plaintexts...
        # ...sealed under one key at one nonce: a genuine reuse pair
        assert bl.sealer.unseal(600, 0, c1) == b"first-execution-plaintext"
        assert bl.sealer.unseal(600, 0, c2) == b"re-execution-plaintext!!!"


# ==========================================================================
# Regression guard: the smoke test's own environment still behaves
# ==========================================================================

def test_smoke_test_module_still_passes(tmp_path, monkeypatch):
    """The 7-check smoke script is the artifact's published entry point;
    this suite must not have disturbed the behaviour it asserts."""
    from sealpoint.tests import smoke_test
    monkeypatch.chdir(tmp_path)
    assert smoke_test.main() == 0


def test_package_exposes_a_version_for_the_results_record():
    import sealpoint
    assert isinstance(sealpoint.__version__, str) and sealpoint.__version__


def test_store_and_anchor_paths_survive_a_directory_move(tmp_path):
    """Sanity: LocalDirStore key mangling is injective enough that two
    distinct object names never collide on disk (the harness relies on
    manipulating those files directly)."""
    store = LocalDirStore(str(tmp_path / "bucket"))
    names = [f"{JOB}/i0/t1/shard{i}.sealed" for i in range(3)]
    names += [f"{JOB}/manifests/{'a' * 64}.manifest"]
    for i, n in enumerate(names):
        store.put(n, bytes([i]))
    assert len(set(os.listdir(str(tmp_path / "bucket")))) == len(names)
    for i, n in enumerate(names):
        assert store.get(n) == bytes([i])
    with pytest.raises(KeyError):
        store.get("nope")
    shutil.rmtree(str(tmp_path / "bucket"))
