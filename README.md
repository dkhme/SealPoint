# SealPoint

SealPoint is a rollback-fresh checkpointing and recovery mechanism for
confidential sharded training on preemptible cloud GPUs. It extends PyTorch
Distributed Checkpoint, seals rank-local objects with AES-256-GCM-SIV, binds the
declared object set in a Merkle-rooted manifest, and anchors the manifest digest
in a Confidential Consortium Framework (CCF) service.

This public repository is the **code release** associated with the Paper A
manuscript, *SealPoint: a single-service anchored recovery protocol for
confidential sharded training*, targeted to *Discover Computing*. The manuscript
and its LaTeX source are supplied privately through the journal submission
system.

## Implemented scope

The repository implements:

- two-phase rank-local sealing and commit;
- single-service anchored recovery with exact-receipt and authenticated-history
  checks;
- CCF and local anchor adapters;
- local and Cloud Storage object stores;
- a fail-closed comparator for divergent service heads;
- tests, measurement harnesses, and Google Cloud provisioning/deployment scripts.

The release does **not** implement a composed end-to-end multi-rank recovery
lifecycle. Attestation-gated key release is a target deployment requirement; the
measured integration used IAM. The comparator refuses divergent heads but does
not establish a canonical head after disagreement. Freshness remains relative to
append-only authenticated anchor history, so consistent rollback of the trusted
service state is outside the realised guarantee.

## Install and test

Python 3.11 and 3.12 were used during development. In a virtual environment:

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
python -m sealpoint.tests.smoke_test
python -m sealpoint.tests.dcp_roundtrip_test
python -m sealpoint.tests.sealpool_test
```

Cloud Storage is imported lazily. Local security tests can use
`LocalDirStore`; cloud paths require the Google Cloud dependencies and
credentials described in `scripts/provision/README.md`.

## Google Cloud deployment

`scripts/provision/` and `docs/CLOUD_RUNBOOK.md` contain the provisioning and
deployment workflow. Project-specific identifiers are represented by
placeholders; users must provide their own project, account, network, storage,
and service values.

## Repository layout

| Path | Purpose |
|---|---|
| `sealpoint/` | checkpoint pipeline, crypto, manifest, storage, anchor, recovery, and tests |
| `ccf_app/` | CCF application for commit and admission records |
| `scripts/provision/` | anonymized Google Cloud provisioning and experiment drivers |
| `scripts/` | measurement and analysis code |
| `docs/CLOUD_RUNBOOK.md` | cloud deployment notes |

## Release and data policy

This public repository contains code and anonymized provisioning/deployment
scripts only. Experimental logs, result JSON, packet captures, derived result
artifacts, and the internal claim-to-evidence index are retained privately and
are not part of the public release. Consequently, a checkout can inspect and run
the implementation and harnesses, but cannot reconstruct the paper's reported
tables without rerunning the corresponding experiments.

The code is available under the MIT License.
