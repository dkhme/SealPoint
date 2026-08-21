# SealPoint — Artifact

**Paper:** *SealPoint: rollback-fresh recovery and attested elastic membership
for confidential sharded training*
**Venue:** Discover Computing (Springer)
**Platform:** Google Cloud (`a3-highgpu-1g`, Intel TDX)
On Google Cloud the only confidential H100 configuration, `a3-highgpu-1g`
under Intel TDX, is sold exclusively under the Spot and flex-start
provisioning models and carries exactly one GPU, so a confidential FSDP job
is necessarily multi-node and necessarily preemptible: its training state
must repeatedly leave the trust boundary onto storage the operator controls,
and workers must rejoin across evictions. AEAD authenticates *what* a sealed
checkpoint contains, never *when* it was written, so an operator who restores
an older, perfectly authentic sealed checkpoint forces a silent rollback.
SealPoint is a sealed sharded checkpoint pipeline (per-shard AES-256-GCM-SIV
under HKDF-derived per-incarnation keys, a Merkle-rooted manifest) plus a
rollback-fresh recovery protocol (append-only freshness anchor, receipt-
verified admission append, attestation-gated key release), built as an
extension of PyTorch Distributed Checkpoint with no driver, kernel, or DCP
modification. **This artifact demonstrates the refusal**: an adversarial
harness that owns the object store outright runs ten gated attacks against
SealPoint and against a fair freshness-free comparator, and the difference
between the two is the price of rollback freshness. It also contains the
benchmark harnesses for the performance research questions. Those harnesses
were subsequently run on the instance: `docs/RESULTS_2026-07-30.md` records the
campaign of 2026-07-30 and is the authoritative statement of what it measured.

---

## Install / quickstart

Requires Python 3.11 (developed and tested on 3.11.9).

```bash
python -m venv .venv
. .venv/Scripts/activate                 # Git Bash on Windows
# . .venv/bin/activate                   # Linux / macOS
pip install -r requirements.txt -r requirements-dev.txt
```

`torch==2.13.0+cpu` is not on PyPI proper; if the plain install fails, use
PyTorch's CPU index:

```bash
pip install torch==2.13.0+cpu --index-url https://download.pytorch.org/whl/cpu
```

`google-cloud-storage` is **optional locally**. `sealpoint/gcs_store.py`
imports it lazily (an AST assertion in the test suite pins that guarantee),
so with it absent the suite skips exactly two tests, with a stated reason,
and everything else runs.

### Run the tests

```bash
python -m pytest sealpoint/tests/ -q
```

Observed on 2026-08-21 with the pinned `pytest==9.1.1`: **261 passed**, no
failures and no skips.

> **The `-o "python_files=..."` override is no longer needed.** Earlier revisions
> of this file told a reviewer to pass
> `-o "python_files=test_*.py *_test.py"` because the default collection missed
> the modules named `*_test.py`. Under the pinned pytest that is no longer true:
> the plain command and the override both collect **261** tests. The override is
> harmless if you prefer to keep it.

> **`ccf` is required for ten of the tests.** `sealpoint/ccf_anchor.py` imports
> the `ccf` package lazily so the runtime keeps its stdlib-only property, and it
> refuses rather than accepts when the package is absent. That refusal is
> correct behaviour, but it means ten of `ccf_anchor_test.py`'s twenty-three
> cases **fail** rather than skip without it, giving `251 passed, 10 failed`.
> `ccf` is therefore listed in `requirements-dev.txt`, and it resolves against
> the pinned `cryptography==49.0.0` without conflict.

Three further modules are standalone scripts, not pytest cases, and print
their own pass/fail table:

```bash
python -m sealpoint.tests.smoke_test           # 7 checks, exit 0 on pass
python -m sealpoint.tests.dcp_roundtrip_test   # 5 checks, real torch DCP
python -m sealpoint.tests.sealpool_test        # 5 checks, worker-process pool
```

### Build the paper

> The manuscript sources are not distributed in this repository, so this
> subsection and [Building the PDF](#building-the-pdf-two-known-upstream-toolchain-quirks)
> below describe the authors' working tree rather than anything a reader can run
> here. Both are retained because `scripts/qa_check.py` ships with the artifact
> and because the two toolchain quirks are worth recording.

```bash
python scripts/qa_check.py     # input/ref/cite/placeholder QA
```

Observed: `OK: 0 hard failure(s) across 14 files`, plus informational notes
(5 orphan labels, 3 `TODO`s, 5 `[XX]` placeholders in Section 8 — the
pending instance results).

The PDF build needs a LaTeX toolchain (MiKTeX/pdflatex + bibtex) and GNU
Make:

```bash
make            # pdflatex, bibtex, pdflatex x2
```

If `make` is not available (it is not, in a stock Git Bash install), run the
`Makefile`'s recipe directly:

```bash
export TEXINPUTS=".:./latex_style:./sections:./figures:./tables:./images:"
export BSTINPUTS=".:./latex_style:"
pdflatex -interaction=nonstopmode paper.tex
bibtex paper
pdflatex -interaction=nonstopmode paper.tex
pdflatex -interaction=nonstopmode paper.tex
```

Every line in the `Makefile` recipe is prefixed `-` (ignore-exit-status) on
purpose — see the two known upstream quirks below.

---

## Claim-to-command

Every research question of Section 8 and every security goal of Section 3,
mapped to the exact command that produces its evidence and the file that
evidence lands in.

Reconciled against the Google Cloud campaign on 2026-08-21. Where a row here
and `docs/claim_evidence.md` disagree, that file is authoritative: it is the
audited claim and evidence matrix, it carries per-row dates, and it records the
corrections and the withdrawals that this summary can only point at.

**Legend**
&nbsp;&nbsp;🟢 **RUNS TODAY**: reproducible on any commodity machine with the
install above; the run below was executed and its output file confirmed.
&nbsp;&nbsp;🔵 **MEASURED ON THE INSTANCE**: requires the confidential
`a3-highgpu-1g` (Intel TDX + H100 in CC mode) and a real Cloud Storage bucket.
The run was executed during the campaign and its output is in `results_raw/`.
&nbsp;&nbsp;🔴 **NEEDS INSTANCE, NOT RUN**. No row currently carries this: the campaign closed every question that needed the instance, and what remains open is listed at the end of the table.
&nbsp;&nbsp;⚪ **NO COMMAND YET**: the paper describes the measurement, the
artifact does not implement it. See `docs/claim_evidence.md`.

### Research questions

Every figure below is a mean over the reps stated in the run's own provenance
block. Where two files measure the same thing, the one to prefer is named.

| RQ | Claim in the paper | Command | Output | Status |
|---|---|---|---|---|
| **RQ1** (commit cost), CPU-side terms | seal / unseal / digest / Merkle / manifest / anchor decomposition, on any machine | `python -m sealpoint.bench.commit_cost --mb 64 --shards 8 --reps 5` | `results_raw/commit_cost.json` | 🟢 |
| **RQ1**, full decomposition | phase-one GPU to CVM snapshot, real Cloud Storage upload, end-to-end phase-two commit, against a live receipt-verifying `CCFAnchor` | `python -m sealpoint.bench.cloud_commit --reps 5 --shards 32 --gcs-bucket "$SEALPOINT_BUCKET"` | `results_raw/cloud_commit_gcp_v2.json` (five seeds, **prefer it**); `cloud_commit_gcp.json` is the three-seed run | 🔵 phase one 357.6 ms for 2 GiB (5,727 MiB/s), sealing 431.2 MiB/s single-threaded, upload 98.4 MiB/s serial against 939.8 MiB/s over sixteen streams, anchor append plus verify 642 ms in loop, end-to-end phase two 28.4 s. Every term reproduces the three-seed run within about 10% **except the parallel upload, which differs by 2.3x**: treat object-store throughput as a range. |
| **RQ1-curve** | steady-state overhead against per-rank state size, 1.00 to 18.07 GiB, under real FSDP | `scripts/size_curve.py OUT.json RESULT.json [...]` over the per-size runs | `results_raw/fsdp_overhead_size_curve_v6_gcp.json` | 🔵 the 3% target at a five-minute interval is **met at 1.00 GiB** (1.88%, 3 of 3 replicates), **on the boundary at 1.82 GiB** (3.05%, 3 of 8 inside, and `claim_evidence.md` records why this instrument cannot resolve it), and **missed at 6.80 and 18.07 GiB** (6.71%, 17.39%). So the claim is a **state-size ceiling**, not a property of the mechanism. Fit over eighteen runs: phase two = 12.01 s/GiB + 3.31 s fixed, r2 0.9986. |
| **RQ1-model** | the overhead expression may be evaluated at intervals other than the one measured | `python scripts/model_validation.py` | `results_raw/fsdp_overhead_1p5b_300s_gcp.json` | 🔵 **validated**: predicted 16.73% against 16.09% measured at a real 298.3 s interval. The harness field `measured_overhead_pct_at_run_interval` is **not** overhead and must never be cited. |
| **RQ1a** | the price of misuse resistance, AES-256-GCM-SIV against bare GCM | `python -m sealpoint.bench.commit_cost --mb 512 --shards 32 --reps 5` in the trust domain | `results_raw/commit_cost_gcp.json` | 🔵 GCM-SIV 437.9 MiB/s against bare GCM 4128.7 MiB/s, a ratio of **9.43x**. Local runs gave 3.84x and 4.97x, and the skeleton projected "up to roughly twice", so the projection is wrong by about a factor of five, in the direction that hurts. |
| **RQ1b** | phase-two sealing must use a persistent worker-process pool; a thread pool delivers nothing | `python scripts/probe_seal_parallelism.py` (threads, with a SHA-256 GIL control) and `python scripts/seal_pool_cost.py` (the pool itself) | stdout; `results_raw/seal_pool_cost_gcp.json` | 🟢 / 🔵 **split**. Threads-are-useless is **confirmed twice on the SKU**: 26 threads gave 0.967x of one thread against a SHA-256 control of 11.07x. The **positive half is refuted**: the shipped 24-worker pool runs 348.3 MiB/s against 474.8 MiB/s for one core, **0.73x**, because every worker pickles its ciphertext back to the parent. The **5.07x warm-pool figure must not be cited.** |
| **RQ1c** | our asynchronous plaintext rung is a fair stand-in for published asynchronous checkpointing | run as a fourth arm beside `train_only` and SealPoint | `results_raw/fsdp_asyncsave_rung_124m_s4{a,b,c}_gcp.json` | 🔵 **split**. Stall means over three runs: `dcp.async_save` **665 ms**, ours **2647 ms**, SealPoint **2523 ms**. So sealing adds no stall this instrument resolves, and our rung costs **3.8x the artifact PyTorch ships**, which makes every absolute percentage in the size curve an upper bound. Phase two must never be subtracted between our arms and `dcp_asyncsave`. |
| **RQ2** (recovery time) | recovery decomposed into provisioning, download, attestation, key release, verification, re-sharding, with cryptographic additions under 10% of the total | `python scripts/rq2_ratio.py` over the measured rates | `results_raw/rq2_recovery_ratio_measured_read_gcp.json`, composed from `provisioning_time_gcp.json`, `download_rate_gcp.json`, `unseal_rates_gcp.json` | 🔵 **as a bound composed from measured rates, and not as a timed recovery.** Every rate is now measured: provisioning 83 s (n=5), object-store read 172.6 MiB/s serial, key release 0.3 s cold and 0.11 s warm, receipt verification 1.86 ms. The composed cryptographic share is **19 to 26%** against the under-10% target, so **the target fails on arithmetic rather than for want of data**. `scripts/rq2_ratio.py` is pure arithmetic over four measured rates plus two constants on a **configured** 21 GiB state. The largest recovery **timed** end to end is 1.82 GiB in 20.3 s. Write "the largest recovery timed end to end", never "performed": a 34.55 GiB state was recovered byte-exactly but never timed as a composition. |
| **RQ3** (manifest scaling) | verification cost against shard count, 10² to 10⁴ | `python -m sealpoint.bench.manifest_scaling --reps 5 --gcs-bucket "$SEALPOINT_BUCKET"` | `results_raw/manifest_scaling_gcp.json` (inside the TDX trust domain); `manifest_scaling.json` is the local run | 🔵 at 10⁴ shards, five reps: Merkle root 7.88 ms, manifest build with digest 19.06 ms, parse and verify 23.21 ms, against **96.36 ms to digest shard contents**. Both instance-hosted terms are closed: manifest fetch plus parse plus digest check runs 36.6 ms at 10² and 94.3 ms at 10⁴, every rep verified. The ratio of content digests to whole-manifest work is 2.3 to 2.5 in the trust domain against about 1.4 on a laptop, so "the shard contents dominate, not the tree" holds **more** clearly on the real SKU. |
| **RQ4** (adversarial harness) | ten gated attacks refused; the fair freshness-free comparator refuses 3/3 integrity attacks and accepts 5/5 freshness attacks, loading genuinely stale state in 3 | `python -m sealpoint.adversarial.harness` | `results_raw/adversarial_results.json`, which a rerun refuses to overwrite: pass `--out PATH` to verify into a scratch file, or `--force` to replace the committed run | 🟢 **10 attacks, 10 refused, `false_refusal_rate` 0.0**, `outcomes_match_documentation` true. False refusals are **0/25**, twenty in process and five against the live anchor. A refusal is a protocol property, so this did not wait on hardware. |
| **RQ4**, live arm | the refusals are not only against a test double | `python scripts/adversarial_live.py` | `results_raw/adversarial_live_gcp.json` | 🔵 the **six** attacks that manipulate only the object store were re-run against the **live CCF deployment and a real Cloud Storage bucket**: all six refuse with the same reason, zero false refusals. The other four stay scoped to the in-process ledger, for four different reasons given in `docs/claim_evidence.md`. |
| **RQ5** (evacuation window) | fraction of a rank's state snapshot, sealed and uploaded inside the 30 s and 120 s preemption-notice windows | `python -m sealpoint.bench.cloud_commit --rq5 --rq5-windows 30,120 --rq5-reps 5 --rq5-upload-streams 16 --gcs-bucket "$SEALPOINT_BUCKET"` | `results_raw/cloud_commit_gcp_v2.json`, `rq5_evacuation` block | 🔵 **the conclusion changed sign for the 120 s window.** With sixteen upload streams and five reps on a 21 GiB rank state: **30 s evacuates 31.0% over 4 waves at 199 MiB/s and does not anchor**; **120 s evacuates the whole state over 13 waves at 236 MiB/s and anchors inside the window**. The first run said neither window anchored, because it uploaded serially. Two cautions: the raw 120 s `evacuated_fraction` reads **100.6%** because whole waves are counted, so report it as "the whole state"; and the fraction is **quantised to whole 1.625 GiB waves**, so all five reps returned identical fractions. **Do not present that zero spread as precision.** |
| Two trust domains, one commit | one atomic commit across two independent TDX instances | `torchrun` over `sealpoint/bench/distributed_commit.py` | `results_raw/distributed_commit_gcp.json` | 🔵 `distinct_hostnames`, `distinct_instance_ids` and `one_anchor_append_per_commit` all **true**, `anchor_appends_by_rank` **[1, 0]**, `cross_rank_recover_matches` true over 32 of 32 shards. The first three had been false on every previous run in the project. **`distinct_key_principals` is false**: both ranks used the instance default service account, so the run shows one principal releasing the key twice. |
| Anchor latency | the cost of a receipt-verified anchored commit | see `scripts/provision/31_ccf_node.sh` onward | `results_raw/anchor_ccf_live_gcp.json` | 🔵 **do not quote one of these as "the" anchor latency without naming its configuration.** Three-node single service, decomposed: about **301 ms** (200.5 ms to committed, 98.7 ms to receipt available, 1.86 ms to verify). Quorum across three independent services: **908 ms**. Single node, in loop during RQ1: **642 to 658 ms**. The paper's "expected in the tens of milliseconds" is **wrong by an order of magnitude**. |
| Key release and TDX measurement | attestation-gated release of the job key | `python scripts/provision/52_p6_release.py` | `results_raw/keyrelease_kms_gcp.json` | 🔵 **measured, not attested.** Two distinct service accounts on two distinct TDX instances each unwrapped `K_J` and matched the pinned digest, and a third was refused at the IAM layer, which is the only refusal that leaves audit evidence on this platform. Cloud KMS enforces the release policy and the provider operates Cloud KMS, so G4 holds only where that enforcement does. |
| GPU attestation | the GPU half of admission evidence is verified, not asserted | `python scripts/provision/64_gpu_attestation.py` | `results_raw/gpu_attestation_gcp.json` | 🔵 NVIDIA's local GPU verifier accepts this H100 in **3 of 3** replicates over a fresh 32-byte challenge, **1522.7 ms mean** (1501.4 to 1563.1), `golden_measurements_matched` and `revocation_checked` true in every replicate. Three boundaries travel with the number: it is the **uncached** path, the two halves of the evidence are **not bound** to each other, and it **authorizes no key release**. |
| Elastic re-admission | a rank evicted mid-training rejoins and resumes from a proven prefix | `python scripts/provision/61_readmission_live.py`, aggregated by `66_readmission_aggregate.py` | `results_raw/readmission_live_gcp.json`, `readmission_live_n5_rep{1..5}_gcp.json` | 🔵 the drill also produced evidence **for** G3 that nobody designed as an attack: the live anchor declined a commit at a superseded epoch from an **honest client with no adversary present**, and the aggregation gate refused to publish a mean over a partial set. |

**What is still not measured**, and is the point of reading
`docs/claim_evidence.md` rather than this table: a **timed** 21 GiB recovery,
ladder rung 1 as a timed plaintext DCP floor, a named state-of-the-art
comparator, and `distinct_key_principals` appearing in one provenance record.

### Security goals (all 🟢)

Observed counts are from runs of exactly these commands, re-run 2026-08-21.
`-k` selectors overlap where a class covers two goals (`TestG3G4Anchor`).
`test_core.py` holds **96** cases, the five selectors below sum to 96, and their
**union is 84**, so the overlap is real and twelve cases in that module match no
selector.

| Goal | What the tests prove | Command | Observed | Where |
|---|---|---|---|---|
| **G1** state confidentiality | per-incarnation HKDF key schedule; nonce bound to (step, shard); coordinate-binding AAD; no (key, nonce) reuse across crash-forced re-execution | `python -m pytest sealpoint/tests/test_core.py -q -k "G1"` | 22 passed | `TestG1KeySchedule`, `TestG1Nonce`, `TestG1SealingCoordinateBinding`, `TestG1NonceReuseAcrossIncarnations` |
| **G2** integrity + set-completeness | exhaustive single-bit-flip over a whole ciphertext; hand-computed Merkle known-answer vectors; CVE-2012-2459 promotion-vs-duplication; deleted / substituted shard refusals | `python -m pytest sealpoint/tests/test_core.py -q -k "G2"` | 29 passed | `TestG2Manifest`, `TestG2RecoveryRefusals` |
| **G3** rollback freshness | the four-case freshness analysis of Section 6, one method per case, including the replayed-admission-receipt regression that the harness found | `python -m pytest sealpoint/tests/test_core.py -q -k "G3"` | 24 passed | `TestG3G4Anchor`, `TestG3FourCaseAnalysis` |
| **G4** attested membership | key release gated on attestation; epoch recorded so membership cannot be equivocated | `python -m pytest sealpoint/tests/test_core.py -q -k "G4"` | 15 passed | `TestG3G4Anchor`, `TestG4AttestedMembership` |
| **RQ4 comparator fairness** | the freshness-free baseline performs *every* integrity check SealPoint does, so the gap is attributable to the anchor and nothing else | `python -m pytest sealpoint/tests/test_core.py -q -k "Fairness"` | 6 passed | `TestRQ4BaselineComparatorFairness` |
| Cloud Storage refusal contract | a 404 becomes `KeyError` (→ a refusal), a transport failure becomes `StoreOperationalError` (→ **not** a refusal), so network flakiness can never inflate RQ4's refusal count | `python -m pytest sealpoint/tests/test_gcs_store.py -q` | 16 passed with `google-cloud-storage` installed; without it the two dependent arms skip | `test_gcs_store.py` |
| CCF anchor client protocol | a returned write is not a commit (poll to `Committed`); `Invalid` aborts rather than retries; operational failure stays distinct from an untrustworthy answer | `python -m pytest sealpoint/tests/ccf_anchor_test.py -q` | 23 passed with the `ccf` package installed; without it 10 fail rather than skip | `ccf_anchor_test.py`, **against a fake transport only. The client itself was separately exercised against the live CCF service, and `results_raw/anchor_ccf_live_gcp.json` is that run.** |

### Baseline ladder (Section 8)

| Rung | Implemented? | Command |
|---|---|---|
| 1. Plaintext DCP floor | 🔵 **partially, and not as a named rung.** The artifact PyTorch ships, `dcp.async_save`, is measured as a fourth arm at 1.82 GiB over three runs, **stall only, 665 ms**, which is what bounds our own asynchronous plaintext rung at 3.8x. The size curve also carries a plaintext arm at all four sizes. Neither is a **timed plaintext DCP floor** across the curve, which is still owed. | see RQ1c |
| 2. Sealed-without-anchor comparator | 🟢 `FreshnessFreeBaseline` in `sealpoint/adversarial/harness.py` | `python -m sealpoint.adversarial.harness` |
| 3. Full SealPoint | 🟢 (security) / 🔵 (performance) | as above, plus `sealpoint.bench.cloud_commit` and `scripts/size_curve.py` |
| 4a. Ablation: AES-256-GCM-SIV vs bare GCM | 🟢 locally / 🔵 on the SKU at **9.43x** | `python -m sealpoint.bench.commit_cost` (prints the SIV/GCM ratio) |
| 4b. Ablation: 30 s vs 120 s notice duration | 🔵 **measured, and the two windows differ in kind**: 30 s evacuates 31.0% and does not anchor, 120 s evacuates the whole state and anchors | `python -m sealpoint.bench.cloud_commit --rq5 --rq5-windows 30,120 --rq5-upload-streams 16` |
| 4c. Ablation: synchronous vs asynchronous sealing | 🔵 **implemented and measured.** `sealpoint/async_commit.py` is the asynchronous path, six cases in `async_commit_test.py` cover it, and RQ1c times it against both `dcp.async_save` and SealPoint. **The `async_overlap` block in `cloud_commit_gcp_v2.json` is a saturation probe, not this ablation**: it commits every ten steps, skips 15 of 20 as already in flight, and its percentage must never be read as steady-state overhead. | `--overlap-steps`, `--overlap-commit-every` on `cloud_commit` |
| 4d. Ablation: manifest granularity (per-tensor vs per-shard) | 🔵 **implemented and measured.** `granularity_ablation` in `manifest_scaling_gcp.json`: at an identical payload, a 100x granularity increase (100 to 10,000 shards) grows the manifest 100x but commit-side work only **1.59x** and recovery-side **1.65x**, so granularity is cheap relative to its manifest. | `python -m sealpoint.bench.manifest_scaling --ablation-shards ... --ablation-payload-mib ...` |
| 4e. Ablation: anchor on the commit path vs batched | ⚪ not implemented | — |
| 5. Named state-of-the-art comparator | ⚪ **not implemented, and this is the largest remaining evaluation gap.** Rung 1's `dcp.async_save` arm is the nearest thing to it and is not a substitute. | — |

---

## What is a test double here

This section exists because the paper makes the same statement, and a
reviewer who mistakes a test double for the deployed component would read
our numbers as something they are not.

- **The anchor in every local run is `LocalFileAnchor`** (`sealpoint/anchor.py`):
  an append-only JSONL file with chained heads and HMAC receipts. It
  reproduces the *interface* and the *receipt semantics* the protocol needs,
  which is what makes the refusal results meaningful. It is **not** a
  trusted service. Consequently:
  - **The anchor timings printed by `commit_cost.py` and `cloud_commit.py`
    are not anchor latencies.** They are local file I/O and are labelled
    `(LOCAL DOUBLE)` in the tools' own output and caveat lists. They are a
    lower bound on what CCF or Nimble on three `n2d` SEV-SNP CVMs will cost,
    and must never be reported as the anchor latency the paper claims.
  - **The pinned-identity check is exercised against `LocalFileAnchor`'s
    identity model**, not against a real CCF service identity and governance
    digest. The cloned-ledger attack is genuinely refused *in that model*.
  - `sealpoint/ccf_anchor.py` is the real client, and it has **never run
    against a live CCF service**. Its full receipt verification (walking the
    Merkle proof to the root, checking the node signature, chaining the node
    certificate to the pinned service identity) is **not implemented**; it
    currently fails closed on structural checks only. No security claim in
    the paper rests on that module.
- **The object store in every local run is a directory** (`LocalDirStore` in
  `sealpoint/store.py`), not Cloud Storage. `cloud_commit.py` labels the
  upload line `[LocalDirStore <path>]` whenever no bucket is configured, and
  its caveat list says outright that the figure is local filesystem I/O and
  must never be reported as a Cloud Storage measurement. This is also what
  lets the adversarial harness *be* the operator: it mutates the directory
  directly, restoring old objects and deleting shards.
- **The GPU is absent.** Without CUDA, `cloud_commit.py` skips the phase-one
  GPU→CVM snapshot entirely and reports GPU confidential-compute mode as
  `unknown` — never as `off`. Any RQ5 fraction measured without CUDA omits
  the snapshot term and is therefore optimistic.
- **The measured numbers that do exist are commodity-laptop numbers.** The
  microbenchmark figures recorded in `docs/notes.md` are single-machine
  Python-on-Windows results. They are reported as preliminary observations
  that changed the *implementation* (worker processes, not threads), and
  explicitly not as this paper's RQ1 result. They also vary run to run: the
  SIV/GCM ratio recorded in `docs/notes.md` is 3.84×, and a fresh run of the
  identical command on the same machine produced 4.97×. Treat any single
  local run as indicative only.

---

## Repository layout

| Path | What it is |
|---|---|
| `sealpoint/crypto.py` | HKDF per-incarnation key derivation; AES-256-GCM-SIV sealing with coordinate-binding AAD |
| `sealpoint/manifest.py` | shard digests, domain-separated Merkle tree (promotes unpaired nodes, never duplicates), canonical manifest and `H(M)` |
| `sealpoint/anchor.py` | anchor interface, commit/admission records, receipts, and **`LocalFileAnchor` (test double)** |
| `sealpoint/ccf_anchor.py` | CCF client — the deployment anchor realization; **client only, never run live** |
| `sealpoint/pipeline.py` | Algorithm 1 phase two (seal → digest → manifest → upload → anchor) |
| `sealpoint/recovery.py` | Algorithm 2: admission, receipt-verified prefix, the refusal predicate |
| `sealpoint/sealpool.py` | persistent worker-process sealing pool over shared memory |
| `sealpoint/storage.py` | DCP integration — a *wrapper* around `FileSystemWriter`/`FileSystemReader`, not a `StorageWriter` subclass |
| `sealpoint/store.py` | `ObjectStore` interface + `LocalDirStore` (test realization, and the harness's attack surface) |
| `sealpoint/gcs_store.py` | Cloud Storage realization; lazy import, 404-vs-transport-failure discipline |
| `sealpoint/tests/` | 261 pytest cases + 3 standalone check scripts |
| `sealpoint/adversarial/harness.py` | RQ4: 10 gated attacks × {SealPoint, fair freshness-free comparator} + 20-trial honest control. Five further honest recoveries ran against the live anchor, so the paper reports **0/25** false refusals. |
| `sealpoint/bench/commit_cost.py` | RQ1 CPU-side decomposition (runs anywhere) |
| `sealpoint/bench/cloud_commit.py` | RQ1/RQ5 on-instance benchmark (degrades gracefully, names everything it skipped) |
| `scripts/probe_seal_parallelism.py` | threads-vs-processes sealing probe with a SHA-256 GIL control |
| `scripts/qa_check.py` | pre-submission QA: `\input` targets, ref/label, cite/bib, placeholder counts |
| `scripts/provision/` | Bash scripts to stand up the Google Cloud testbed — **see `scripts/provision/README.md`; costs start at step 20** |
| `results_raw/` | raw JSON from every recorded run, with provenance and caveats |
| `docs/plan.md` | resume state: what is done, what is blocked |
| `docs/notes.md` | invariants, platform facts, known upstream bugs, measured findings |
| `docs/claim_evidence.md` | **the claim–evidence matrix**: every paper claim, its evidence, its command, its honest status |
| the manuscript | **not distributed in this repository.** This artifact carries the code, the harness, the provisioning scripts and the raw output only. |

---

## Building the PDF: two known upstream toolchain quirks

Both are in the Wiley template files, not in this paper's sources, and
neither prevents a complete, correctly paginated `paper.pdf`. They are
documented in full in `docs/notes.md`; the short version, so a reviewer
building the PDF is not alarmed:

1. **`NJDnatbib.sty` / `wileyNJD-Chicago.bst` parity warning.** Repeated
   `pdflatex` passes after `bibtex` *strictly alternate* between a clean
   exit and `! Missing = inserted for \ifnum` at the first multi-citation.
   Odd passes are clean, even passes hit it, and no number of extra passes
   converges. Under plain `-interaction=nonstopmode` this is **not fatal** —
   pdflatex inserts the missing token and still writes a complete
   `paper.pdf` on every pass. It only becomes a hard failure under
   `-halt-on-error`, which is a debugging flag and not part of the
   `Makefile` recipe. Root cause: the two files came from two *different*
   unofficial mirrors and were never a tested matched pair; the trigger is
   bibtex assigning `natexlab` a/b/c suffixes to the five `gcp-*` entries
   that share an (author, year). *Residual:* citation numbers may be stale
   by one pass — verify numbering before treating any in-text citation
   number as final. This is why every `pdflatex`/`bibtex` line in the
   `Makefile` is prefixed `-`.

2. **`wileyNJD-Chicago.bst` stack underflow.** The mirror's own README
   documents it: "You can't pop an empty literal stack" around line 1737,
   correlated with a missing `pages` field. Real, DBLP/USENIX/VLDB-verified
   page ranges were added where they could be confirmed; five entries whose
   page ranges could not be confirmed still trigger the warning, and page
   numbers were **not invented** to silence it. Cosmetic BibTeX warning
   only.

---

## Data availability

Raw outputs of every recorded run live in `results_raw/`, each carrying its
own provenance block (host, CPU count, library versions, timestamp, git
commit) and its own caveat list naming what the run did *not* measure.
`docs/claim_evidence.md` maps every claim in the paper to the evidence and
the command, and marks what is not yet supported.

## Redaction in the raw output

Every occurrence of the Google Cloud project identifier has been replaced by the
literal string `PROJECT_ID`, and one caller IP address in the key-release audit
evidence by the literal string `REDACTED`. The substitution reaches resource
paths, service account principals, the bucket name and the fully qualified
internal hostnames recorded in each run's provenance block, including the four
records inside `results_raw/shutdown_evacuation_records_gcp.tgz`.

The redaction changes no measured value. It was verified by extracting every
numeric token from every file before and after the substitution and confirming
that the two collections are identical apart from the two fragments of the
removed IP address. A reader will therefore find
`sealpoint-w0.us-central1-a.c.PROJECT_ID.internal` where a run recorded a
project identifier, and `gs://sealpoint-rq1-PROJECT_ID-uc1` where it recorded a
bucket. Nothing else in the raw output has been altered.

## License

MIT. See [`LICENSE`](LICENSE). It covers the code, the harness, the provisioning
scripts and the raw output in this repository. The manuscript is not distributed
here and is not covered.

## Citation

[TBD] — the paper is unpublished; there is no DOI, volume, or page range to
cite. `paper.tex` calls `\articledoi{}` with an empty argument for exactly
this reason.
