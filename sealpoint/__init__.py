"""SealPoint: sealed checkpointing with rollback freshness.

Artifact for the paper "SealPoint: Sealed Checkpointing with Rollback
Freshness for Confidential FSDP Training on Preemptible Cloud GPUs".

Module map (mirrors the paper's design sections):
  crypto    -- incarnation-key derivation and AES-256-GCM-SIV sealing
               (paper Section 4, "The Two-Phase Commit Pipeline")
  manifest  -- shard digests, Merkle root, canonical manifest
               (paper Section 4, "The Manifest and the Commit Point")
  anchor    -- append-only freshness anchor interface; commit and
               admission records; receipts (paper Section 5)
  recovery  -- Algorithm 2: recover/admit with the refusal predicate
               (paper Section 5, "Recovery as an Anchored Admission")
  store     -- object-store interface (Cloud Storage in deployment,
               a local directory in tests)

The security-critical invariants live in crypto.py and recovery.py and are
cross-referenced to the paper's algorithms line by line. Do not "simplify"
them without re-reading paper Sections 4-6.
"""

__version__ = "0.1.0"
