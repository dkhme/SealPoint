# SealPoint

**Paper A:** *SealPoint: a single-service anchored recovery protocol for
confidential sharded training*

**Target venue:** Discover Computing (Springer)

**Primary manuscript:** `paper_A.tex`

SealPoint addresses rollback of encrypted training checkpoints. It seals the
objects produced by PyTorch Distributed Checkpoint with AES-256-GCM-SIV, binds
the declared object set in a Merkle-rooted manifest, and anchors the manifest
digest in a replicated CCF service. Recovery begins with a challenge-bearing
admission append, verifies the exact receipt and ordered history, and selects the
latest commit preceding that append.

The repository makes the implementation boundary explicit:

- the artifact implements two-phase commit and the rank-local recovery core
  through one replicated CCF service;
- end-to-end multi-rank group admission and recovery are not implemented;
- G3 is ledger-relative and assumes append-only service state plus correct
  service-authenticated history; consistent rollback of that provider-operated
  service is outside the realised guarantee;
- the three-service comparator can refuse divergent heads but has no successful
  recovery or canonical-incarnation rule;
- attestation-bound evidence, attestation-gated key release, and release after
  receipt/history/manifest verification are target deployment requirements;
  measured callers use IAM and pass an already released key to the rank-local
  recovery API.

The retained evaluation reports ten gated security outcomes: eight
single-service recovery refusals, one key-schedule probe with no repeated
key--nonce pair, and one divergent-head comparator refusal. The baseline accepts
six cases: five freshness cases, three loading stale state, plus an orthogonal
long-lived-key case. Twenty-five honest single-service recoveries produce no
false refusal. Infrastructure evidence is component-level rather than a composed
multi-rank lifecycle.

## Install and test

Python 3.11 and 3.12 were used in the retained runs. Install the runtime and test
dependencies in a virtual environment:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt
```

The `ccf==7.0.10` dependency is required for receipt verification, including the
retained real-receipt fixture. Run the complete pytest collection with:

```bash
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
```

Three standalone checks are not pytest modules:

```bash
python -m sealpoint.tests.smoke_test
python -m sealpoint.tests.dcp_roundtrip_test
python -m sealpoint.tests.sealpool_test
```

Cloud Storage is imported lazily. Local security tests can use `LocalDirStore`;
deployment paths require the Google Cloud dependencies and credentials described
in `scripts/provision/README.md`.

The manuscript sources are maintained separately; this public repository
contains the implementation, retained outputs, reproduction scripts, and the
audited claim-to-evidence matrix.

## Claim-to-evidence index for Paper A

| Paper A result | Reproduction or retained evidence | Boundary |
|---|---|---|
| Partial 21 GiB recovery scenarios | `python scripts/rq2_ratio.py`; inputs `download_rate_gcp.json`, `unseal_rates_gcp.json`, `gpu_attestation_gcp.json`, and the retained prior composition | Arithmetic over measured inputs; excludes anchor append, authenticated-history query, and re-sharding; largest timed recovery is 1.82 GiB |
| Recovery fidelity at 1.82 GiB | `results_raw/resume_train_124m_gcp.json` | One run; 20 post-recovery steps |
| Logical membership-name transition | `scripts/provision/65_readmission_n5.sh`, `66_readmission_aggregate.py`; `readmission_live_n5_*_gcp.json` | Five sequential episodes on one confidential GPU VM; unbound evidence and IAM release |
| Two-principal commit | `scripts/provision/68_s1b_two_domain_kms.sh`; `distributed_commit_kms_n5_rep*_gcp.json` | Five sequential episodes across distinct CPU VM identities; TDX requested by provisioning, but the episode files retain no same-instance quote/API flag |
| World-size-one to world-size-two load | `scripts/provision/72_reshard_two_phase.sh`; `resume_reshard_ws1to2_*_gcp.json` | One CPU/Gloo run with real object storage and a test-double anchor; ranks receive different incarnations and no post-load group commit runs |
| Single-service adversarial harness | `python -m sealpoint.adversarial.harness`; `adversarial_results.json`; derived `adversarial_results_accounting.json` | In-process ledger; the sidecar separates nine refusal cases from one safe key-schedule probe without rerunning the frozen result |
| Live object-store attack rerun | `python scripts/adversarial_live.py`; `adversarial_live_gcp.json` | Live CCF and Cloud Storage; six of six refused |
| CCF receipt and comparator components | `anchor_ccf_live_gcp.json`, `sealpoint/tests/fixtures/ccf_receipt_live.json` | Single-service append/receipt is deployed; comparator timing and disagreement are components, not successful recovery |
| Exact receipt verification | `anchor_ccf_live_gcp.json` | 1.86 ms mean over 30 appends, printed as 1.9 ms |

`docs/claim_evidence.md` is the authoritative detailed matrix. Historical rows
remain in that file for auditability; the newest authoritative block supersedes
them.

## Security boundaries

- **G1, state confidentiality at rest.** Nonce coordinates must be unique
  across commits within an incarnation and globally disjoint across ranks; the
  adapter does not enforce those two obligations. AES-GCM-SIV prevents bare
  GCM's catastrophic reuse failure but repeated nonce/AAD can still reveal
  plaintext equality.
- **G2, integrity and completeness of the manifest-declared set.** The current
  fragment path does not authenticate the expected-rank roster, so contribution
  completeness outside the declared set is not established.
- **G3, ledger-relative rollback freshness.** The CCF client rejects
  missing/zero claims digests and gaps in returned indices, and verifies receipts
  against the pinned service identity. Honest record values and append-only
  service state remain trusted application/service functions.
- **G4, target deployment requirement.** TDX/GPU evidence is not bound to key
  holders, and Cloud KMS release is IAM-authorised in the measured deployment.

The provider operates the measured anchor, attestation, and KMS services. The
paper therefore uses a split-function adversary model: provider control is
adversarial except for the explicitly named trusted service functions.

## Test doubles and deployed components

- `LocalFileAnchor` is the in-process append-only ledger used by the main
  adversarial harness. It exercises the protocol interface, not the deployment
  trust boundary.
- `CCFAnchor` is the deployed client. It was validated against CCF 7.0.10 on
  three Google Cloud SEV-SNP confidential VMs, and its offline tests verify a
  retained genuine receipt, proof, node signature, endorsement chain, and pinned
  service identity.
- The CCF nodes ran with CCF's platform override set to virtual. The guest VMs
  were confidential, but CCF itself was not hardware-attested.
- `LocalDirStore` is the local adversarial object store; `GCSStore` is the Cloud
  Storage implementation used by live component runs.

## Repository layout

| Path | Purpose |
|---|---|
| `sealpoint/crypto.py` | HKDF-derived incarnation keys and AES-256-GCM-SIV |
| `sealpoint/manifest.py` | Canonical manifest, shard digests, and Merkle root |
| `sealpoint/pipeline.py` | Two-phase sealing/commit core |
| `sealpoint/recovery.py` | Rank-local single-service recovery core |
| `sealpoint/ccf_anchor.py` | CCF append, receipt, history, and pinned-identity checks |
| `sealpoint/witness.py` | Fail-closed multi-service head comparator |
| `ccf_app/` | CCF JavaScript application for commit/admission records |
| `results_raw/` | Retained measurements and adversarial outcomes |
| `docs/claim_evidence.md` | Authoritative claim/evidence/boundary matrix |
| `scripts/provision/` | Testbed provisioning and experiment drivers |

## Data availability

Retained outputs support every reported result. For the 908 ms comparator
timing, only the sample count and aggregate statistics were persisted; the five
individual samples were not. Published outputs replace the Google Cloud project
identifier and one caller address with placeholders, without changing measured
values.

The implementation and retained outputs are distributed under the MIT licence.
