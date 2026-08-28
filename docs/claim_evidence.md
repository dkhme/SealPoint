# SealPoint Claim and Evidence Matrix

PLAYBOOK.md Stage 4 mandates this document. Its value is **not** the rows
marked SUPPORTED; it is the rows marked NOT YET. A claim and evidence matrix
that came out all green would mean it was written to flatter the paper
rather than to audit it.

**Recompiled 2026-07-31** after the large-state campaign: the three-point size
curve at N=3, the partial-drain defect and its consequences, the 300 s model
validation, and the confidential-interconnect control. The previous compilation
was 2026-07-30 and predates all of them. Individual rows carry later dates, and
this header is the date of the last full recompilation rather than of the last
edit.

### Authoritative Round 4 scope (2026-08-28; frozen cloud evidence)

This block supersedes Round 3 and every broader historical row below. No cloud
experiment was rerun; local client/test hardening does not alter a measured
value.

- **Claim shape:** SealPoint specifies group recovery and implements its
  two-phase commit and rank-local, single-service core. G3 is explicitly
  ledger-relative: the provider is adversarial outside the named trusted
  service functions, while consistent rollback of that provider-operated
  service remains outside the realised guarantee.
- **Attack accounting:** eight single-service cases end in recovery refusal; a
  ninth key-schedule probe produces no repeated key--nonce pair; the separate
  comparator refuses one divergent-head case. These are ten gated outcomes and
  nine refusals. The baseline accepts six: five freshness cases, three loading
  stale state, plus its orthogonal long-lived-key case. An unanchored design can
  use a per-run salt, so the sixth is not attributed to absence of the anchor.
  `results_raw/adversarial_results_accounting.json` derives this split from the
  frozen run without changing or rerunning it.
- **G4:** attested membership and the placement of key release after history and
  manifest verification are target deployment requirements. The rank-local API
  receives an already released key; measured callers use IAM and unbound
  evidence.
- **Client hardening:** the CCF client now refuses a missing/zero claims digest
  and any gap in history indices through the receipt. Correctness of the
  service-authenticated record values remains an application-contract
  assumption. The client pins the service identity, not a separate governance
  digest.
- **Partial RQ2 composition:** the pooled bar is a projected scenario, not the
  current pipeline measured at 21 GiB. `scripts/rq2_ratio.py` now reproduces
  75.36/283.12 s (26.62%) and 49.65/257.41 s (19.29%) from the retained inputs;
  the frozen derived JSON remains historical.
- **Component provenance:** the two-principal episode files directly establish
  distinct CPU VM identities and IAM principals. TDX was requested by the
  provisioning path, but those same files retain neither an API confidential-VM
  flag nor a quote.
- **Artifact consistency:** the public README, dependency list, and comparator
  self-description are brought to this scope. CCF 7.0.10 is a required receipt-
  verification dependency.

### Authoritative Round 3 scope (2026-08-27; frozen evidence)

This block supersedes the Round 2 block and any broader historical row below.
No cloud job, experiment, benchmark, or test suite was rerun.

- **Protocol versus artifact:** SealPoint specifies a group recovery protocol.
  The artifact implements two-phase commit and the rank-local, single-service
  recovery core; it does not implement end-to-end multi-rank recovery. The
  prototype bootstraps epoch/incarnation 0 out of band for the initial commit;
  recovery admissions thereafter receive the service-assigned index.
- **G1:** the wrapper enforces unique shard indices only within a commit. Using
  the same `(step,index)` at most once across commits in one incarnation, and
  allocating disjoint indices across ranks, are caller obligations the artifact
  does not enforce. AES-GCM-SIV misuse resistance is the fallback.
- **G3:** freshness is conditional on one service remaining append-only and on
  its deployed application contract returning a nonzero claims digest over the
  exact submitted record plus complete, correct service-authenticated ordered
  history through the admission index. At Round 3 the client did not enforce
  nonzero/completeness; Round 4 now rejects zero digests and index gaps. The
  append orders records, not active execution.
- **G4:** the ledger commits caller-submitted membership and evidence digests; it
  authenticates their bytes and order, not evidence validity or binding to key
  holders. Attestation-bound evidence and key release remain target-only. The
  measured path obtains unbound evidence and authorises release through IAM.
- **Attack evidence:** nine gated attacks apply to and are refused by the
  single-service path. One separate divergent-head attack is refused by the
  three-service comparator. The total remains ten; the freshness-free baseline
  accepts six, and the 25 honest controls are single-service recoveries.
- **Partial RQ2 composition:** both 21 GiB bars include provisioning, download,
  unsealing, hashing, quote read, GPU evidence, key release, and exact receipt
  verification; both exclude anchor append, authenticated-history query, and
  re-sharding. Frozen arithmetic is original: 75.4 s crypto/evidence and 283.1 s
  total (27%); pooled: 33.5 s unseal, 49.6 s crypto/evidence, and 257.4 s total
  (19%). The retained script/derived JSON is stale because it predates the fixed
  pooled setup term and GPU-evidence addition; it remains frozen and must not be
  treated as authoritative. The largest timed recovery remains 1.82 GiB.
- **Component evidence:** all Paper A GPU measurements use
  `a3-highgpu-1g`; no Paper A experiment composes multi-GPU recovery. The
  CPU/Gloo test-double run establishes DCP load/trajectory only: rank 0 received
  incarnation 2, rank 1 incarnation 1, and no post-load group commit ran. The
  live-anchor attempt fails because each rank submits an admission.
- **Conditional destruction bound:** while the latest anchored manifest and all
  named objects survive, loss is bounded by the achieved commit interval plus
  phase two of an interrupted commit. Total erasure is unbounded availability
  loss.
- **Related work:** the full SENTRA preprint describes secret-shared state, a
  versioned enclave KVS, DPSS resharing, and collective attestation. Its evaluated
  prototype is CPU/Intel SGX, not a GPU checkpoint path, and implements only
  part of its distributed committee-selection protocol.
- **Author/hardware holds:** the provider/control-plane threat allocation and
  the dated Spot/flex-start wording are intentionally unchanged. They require an
  author threat decision and hardware/platform re-verification, respectively.

### Round 2 salvage scope (2026-08-26; no new experiment)

This section supersedes any broader wording in historical rows below.

- **Implemented result:** recovery through one replicated CCF service. An exact
  receipt authenticates the admission append; an authenticated ordered-history
  query supplies the records through that index; recovery chooses the latest
  commit preceding the append. The append orders records, not active execution.
- **Open extensions:** the three-service comparator can fail closed on divergent
  heads but supplies no canonical incarnation and has no successful recovery
  path; attestation-gated key release is specified, whereas the measured release
  is IAM-authorised.
- **G2 scope:** the anchor protects integrity and completeness of the objects
  declared by its manifest. Multi-rank fragment metadata is collected through
  the adversarial object store without authenticating an expected-rank roster, so
  contribution completeness is not established. The same multi-rank caller must
  allocate globally disjoint nonce indices; the aggregator does not enforce it.
- **Evaluation scope:** the five membership-name and five two-principal episodes
  are sequential episodes on a shared ledger. They are respectively a logical
  name transition on one A3 and a CPU-only two-TDX-principal commit. The
  world-size-change result is one CPU/Gloo run using the real object store and a
  test-double anchor. They are component drills, not a composed execution.
- **Recovery composition:** 19% and 27% are two illustrative serial scenario
  compositions for a configured 21 GiB state. They include admission evidence;
  they are neither an end-to-end measurement, an uncertainty interval, nor an
  upper bound. The largest timed recovery remains 1.82 GiB.
- **Removed from Paper A:** the companion study's 1.88% throughput claim and the
  Cost-in-Brief subsection are not load-bearing evidence for this manuscript.
  Volatile source-line and test-count claims were also removed.

### What moved on 2026-08-11 (audit pass, no new measurement)

The cells below were **weaker or staler than the manuscript they audit**, which is
the one failure mode that makes this document worse than having none (finding
R2-11). A stale row here is not a harmless lag: this file is the Rule 7
instrument, so a reviewer who checks the paper against it and finds the paper
claiming more is entitled to disbelieve the paper. Corrected:

| Cell | Was | Now |
|---|---|---|
| RQ2 row, and the RQ2 bullet in the NOT YET list | "NOT YET as a ratio"; "what remains unmeasured is the object-store **read** rate alone" | the read rate was measured 2026-07-31 (`download_rate_gcp.json`); the ratio is stated in the paper as 19 to 27%, as **arithmetic over four measured rates plus two constants** on a **configured** 21 GiB state |
| A1 | "PARTIAL ... what is not yet demonstrated is the below 3 percent at a 5-minute interval figure" | **met at 1.00 GiB in 3 of 3 replicates at 1.88%**, on the boundary at 1.82, missed above |
| A3 | "0/20 false refusals" | **0/25**: twenty in process and five against the live anchor |
| RQ4 claim | "0/20 false refusals" | same correction |
| RQ4 evidence | "the other four revert, fork, or clone ledger state" | only **two** of the four do; `sec:rq4` gives four different reasons (finding COH-7) |
| Open item 4 | "the only unmeasured term left is the object-store read rate" | the read rate is measured; what does not exist is a **timed** recovery of a 21 GiB state |
| RQ1-curve row and open item 5 | "so above 2 GiB the miss belongs to the cadence and the state size rather than to confidentiality" | **false, and this document is where the error entered the paper.** The plaintext arm is INSIDE the target at 1.82 GiB (1.32%, crossover 132 s). Scoped to the two sizes measured, with the 1.82-to-6.80 GiB band stated as unmeasured |
| P8 | "roughly 597x" in the claim column | two to three orders of magnitude, up to 597x on a **single unreplicated pair** and the largest of six ratios spanning 146x to 597x, matching the caption and the introduction (finding R2-05) |

Two things this pass did **not** do. It did not recompute any measured number, and
it did not withdraw the 1.82 GiB boundary claim: that claim is correct about the
four measured sizes and now carries its own fragility instead (finding RIG-02).

### What moved on 2026-08-07

Two rows changed status from measured-but-unreported to reported: **D7** and the
new **D8**. Both had been measured on live infrastructure since 2026-07-31 and
appeared in no section of the manuscript, while the Setup paragraph's non-claim
implied that nothing about membership had been measured. They are now Section 8's
`sec:eval-membership`. Both are N=1; plan item S1 in `../../7-aug.md` replicates
them to N=5 and adds the two timings D8 records as null.

### What moved on 2026-07-31, in one place

| Row | Was | Now |
|---|---|---|
| **P8 (interconnect)** | did not exist; the slowdown was reported cause-unknown | **MEASURED, 597x**, by a 2x2 control |
| RQ1 | one run per size, phase two from a partial drain at 1.82 GiB | **N=5 at 1.82 GiB, N=3 at the two larger**, both drain defects found and gated, and the **3% target now MISSED at every size** |
| **M2 (saturation)** | did not exist | new row: at 18.07 GiB the requested cadence is unsustainable, 2 of 3 runs skipped commits, and the destruction bound is the ACHIEVED interval |
| **X1 (cross-check)** | the subsection promised a first-principles reconciliation and did no arithmetic | **353 MiB/s implied against 348 measured**, 1.4% apart, sharing no instrument; the identity it replaces confirmed nothing |
| RQ1 model | derived at 300 s, never checked there | **VALIDATED**: 16.09% measured against 16.73% predicted |
| RQ1b | "warm pool plus shared memory 5.07x" carried as support | **REFUTED on this SKU**: the shipped pool is 0.73x one core; the fix is worth 2.27x |
| RQ4 | scoped to `LocalFileAnchor` | still scoped, but **6 of 10 re-run against live CCF and real Cloud Storage, 6/6 refused** |
| P3 note (402 to 940 MiB/s) | unexplained 2.3x spread | **the gap to the commit path is CONCURRENCY**, and the commit path is serial |
| **M1 (measurement integrity)** | did not exist | new row: the drain defect and the rule that prevents it |

### What is still NOT YET, which is the point of this document

* ~~**RQ2 as a ratio.**~~ **RESTATED 2026-08-11 (finding R2-11).** This bullet
  said "only the object-store **read** rate is still outstanding", which stopped
  being true on 2026-07-31: `results_raw/download_rate_gcp.json` measures it at
  172.6 MiB/s serial (`provenance.measured_utc` 2026-07-31T23:44:08Z), and
  concurrency is worth 0.92x on reads against 5.7x on writes. Both platform terms
  are therefore measured, provisioning at 83 s over five samples and the read rate
  directly, and the paper states the ratio. What is still NOT YET is a different
  thing, and it is stated in the RQ2 row below: **no 21 GiB recovery was ever
  performed.** The 19 to 27% is `scripts/rq2_ratio.py` arithmetic over four
  measured rates plus two constants, applied to a **configured** state size, and
  the largest recovery **timed** end to end is 1.82 GiB in 20.3 s. A 34.55 GiB
  state was recovered byte-exactly but not timed as a composition, so "the largest
  recovery performed" would be the wrong phrase and must not be written.
* **FINDING-1.** `QuorumAnchor.proven_prefix` detects ledger truncation but not
  insertion. Verified live, deliberately not patched, bounds what G3 may claim.
* **G4's release authority.** Cloud KMS enforces the release policy and the
  provider operates Cloud KMS, so G4 holds only where that enforcement does. Now
  named as a residual in the paper rather than assumed away.
* **The 3b size point.** 34.55 GiB commits once and recovers byte-exactly, then
  OOMs on repetition. Reported as a measured ceiling of the artifact, roughly 5 to
  6 times the state in host memory per commit. No steady-state row exists and none
  is claimed.
* **The two measured optimisations.** Concurrent upload (5.7x) and the seal-pool
  fix (2.27x) are measured but **not implemented**, so no result in this paper
  includes them.
* ~~**A sustainable cadence at 18.07 GiB.**~~ **STALE ENTRY, corrected
  2026-08-08.** This said no steady-state run at 18.07 GiB uses an interval above
  its own commit cost more than once, and named taking it to N=3 as the obvious
  next run. That run already exists and predates this entry:
  `fsdp_overhead_1p5b_300s_gcp.json` and its two replicates, at
  `--commit-every 644`, each take **5 of 5 commits with none skipped**, which is a
  sustained non-saturated cadence at N=3, and Section 8 already reports them as
  the model validation. The entry was never updated after that campaign. Recorded
  as a correction rather than deleted, because a claim-and-evidence matrix that
  lists a closed gap as open is the same class of defect as one that lists an open
  gap as closed, and this document exists to catch both.
* ~~**A clean separation of systematic from random spread at 1.82 GiB.**~~
  **CLOSED 2026-08-08.** This gap asked for "runs interleaved across sessions
  rather than appended to one", and that design was run: three replicates early
  in a fresh instance session took the point to N=8. The separation came out
  against the systematic reading. The fresh three mean **305.1 s** against the
  first five's **305.2 s**, and they span 283 to 318 s, most of the original
  range, within half an hour on new hardware. Over the eight, the baseline step
  correlates **+0.099** with the crossover while phase two correlates +0.665, the
  stall +0.687 and f +0.699; reps 5 and 7 have baselines within 0.04 ms of each
  other and crossovers 48.4 s apart. The 2.5 to 3% baseline difference is real and
  is **not what moves the crossover**, and since the baseline enters only as the
  denominator of f it has the wrong sign to explain a high one. The range is
  therefore run-to-run variance, which means **more replication will not narrow
  it**. Evidence: `fsdp_overhead_124m_5k_rep{6,7,8}_gcp.json`,
  `fsdp_overhead_size_curve_v5_gcp.json`, driver
  `scripts/provision/run1.sh`.

## Status vocabulary

| Status | Means |
|---|---|
| **SUPPORTED** | Real data exists, from a run that was executed, and it supports the claim at the stated scope. |
| **SUPPORTED (scoped)** | Real data exists, but under a test double or in a model narrower than the deployment the claim describes. The scope limitation is stated in the row. |
| **DOCUMENTARY** | A platform fact, not an experimental result. Supported by primary documentation recorded in `docs/notes.md`; no experiment can or should be asked for it. Re-verify before submission, since Google Cloud is a fast-moving product surface. |
| **PENDING INSTANCE** | The artifact implements the measurement; nobody has run it on the confidential `a3-highgpu-1g` yet. The command exists. |
| **NOT YET** | **The artifact does not implement the measurement at all.** There is no command. These are the rows that matter. |

---

## 1. Platform claims (abstract, Section 1, Section 2)

P1 through P7 carry the paper's opening argument and none is an experimental
result. P8 is the exception and is marked as such: it was documentary-adjacent
until a control measured it.

| # | Claim | Evidence | Status |
|---|---|---|---|
| P1 | Confidential `a3-highgpu-1g` is offered under Spot and flex-start **only**; there is no on-demand confidential A3, so preemptibility is a condition of access | Google Cloud documentation, verified 2026-07-28; enforced in `scripts/provision/20_create_worker.sh` | DOCUMENTARY |
| P2 | A confidential A3 instance carries exactly one GPU, so any sharded job spans multiple confidential VMs and every eviction is a membership change | same | DOCUMENTARY |
| P3 | The instance's network interface is 25 Gbps | **RESOLVED 2026-07-30.** Google's machine-family table and the Compute API agree on 26 vCPU, 234 GB, 25 Gbps for `a3-highgpu-1g` in all three confidential-A3 zones. The 1,000 Gbps figure that third-party trackers report belongs to `a3-highgpu-8g`. | DOCUMENTARY, **no longer disputed** |
| P4 | Spot preemption: metadata `instance/preempted`, ACPI G2, 30 s default and 120 s preview notice | same | DOCUMENTARY |
| P5 | flex-start: 7-day maximum run duration, non-preemptible once RUNNING | same | DOCUMENTARY |
| P6 | Google Cloud publishes no managed confidential-ledger service, so self-hosting the anchor is forced rather than preferred | same; and P1 self-hosted it, which is the practical confirmation | DOCUMENTARY |
| P7 | Confidential A3 exists in exactly `europe-west4-c`, `us-central1-a`, `us-east5-a` | same; enforced in `scripts/provision/00_env.sh` | DOCUMENTARY |
| P8 | **Enabling Intel TDX costs two to three orders of magnitude on cross-node NCCL all-reduce, up to 597x at 64 MiB on a single unreplicated pair**, from at or near the 25 Gbps line rate down to single-digit or low-teens MiB/s (claim column aligned 2026-08-11 with the abstract, the introduction and the `tbl_interconnect` caption, which all carry both caveats) | **MEASURED 2026-07-31 by a 2x2 control**, `results_raw/nccl_{default,restricted}_{confidential,nonconf}_gcp.json`, probe `scripts/provision/nccl_probe.py`. Non-confidential pair 2.1 to 3.2 GiB/s in BOTH NCCL environments; confidential pair 5 to 9 MiB/s in both. Control instances matched the confidential pair on machine type, zone, image family, driver, torch 2.13.0+cu130 and NCCL 2.29.7, with `confidentialInstanceConfig` verified empty, and were deleted after measuring. **Precision caveat added 2026-08-11 (finding R2-05): every cell behind the table is ONE timed collective preceded by one untimed warm-up, so 597x is a single unreplicated pair and the largest of the six ratios these rows support, which span 146x to 597x.** The two confidential cells at 64 MiB differ by 1.77x between NCCL environments (5.3 and 9.4 MiB/s), which is what marks the confidential cells as noisy. The effect size that replicates across all six is "two to three orders of magnitude"; quote 597x with both caveats or quote the band. | **SUPPORTED** as a two-to-three-orders-of-magnitude effect, and it is an experimental result rather than documentation. The specific 597x is unreplicated |

**P8 is the row that changed the paper's structure.** The evaluation measures
commit cost at world size one, and that choice previously rested on a slow
collective whose cause the paper declined to guess at, which a reviewer could read
as a misconfiguration excusing a convenient decision. It now rests on a control
with a single explanation and no interaction: the NCCL environment changes nothing
measurable in either hardware condition, and TDX changes everything in both. Two
candidate causes are eliminated rather than argued away, since the non-confidential
pair reaching line rate also rules out a mis-stated interface and a misconfigured
zone. The mechanism is reported as consistent with the platform documentation
(encrypted device traffic staged through bounce buffers, no GPUDirect) rather than
proven, because we measured the effect and not the mechanism.

**One measured observation qualifies P3 without contradicting it.** The link
is 25 Gbps, but the throughput reached against Cloud Storage over sixteen
concurrent streams was 402 MiB/s in the first instance run and 940 MiB/s in
the second, between a seventh and a third of the interface. For RQ1's upload
term and RQ5's evacuation arithmetic the binding resource is the store, not
the interface. Quoting 25 Gbps as an achievable rate would be wrong even
though 25 Gbps is the correct interface speed, and the 2.3x spread between
two runs on the same instance and bucket means this term must be quoted as a
range.

**Resolved 2026-07-31: what separates those figures from the commit path is
concurrency, not object size.** `results_raw/upload_rate_gcp.json` measures, at the
1 GiB object size the pipeline actually emits, 101.8 MiB/s for four objects written
serially, 91.0 MiB/s for sixty-four 64 MiB objects written serially, and
580.9 MiB/s for eight objects across eight streams. So the commit path's 91 to
102 MiB/s is a **serialisation cost and not a platform ceiling**, object size is
nearly irrelevant by comparison, and concurrency is worth 5.7x on the term that is
77% of phase two. The 2.3x spread between the two 16-stream runs is still
unexplained and the range still stands.

---

## 2. Security-goal claims (Section 3 goals, Section 6 analysis)

All commands below run today, on any machine.

| # | Claim | Evidence | Status |
|---|---|---|---|
| G1 | State confidentiality for the implemented rank-local path; within-commit indices are unique, while cross-commit `(step,index)` uniqueness per incarnation is a caller obligation | The nonce-harvest scenario observes no repeated pair across crash-forced re-execution; AES-GCM-SIV is misuse resistant | **SUPPORTED only at this scope.** The wrapper enforces within-commit uniqueness. It does not enforce cross-commit uniqueness or disjoint multi-rank ranges; those are caller obligations, with misuse resistance the fallback. |
| G2 | Modification, omission, or substitution among objects named by the anchored manifest is detected before load | 29 tests incl. exhaustive single-bit-flip, Merkle known-answers, and three harness integrity attacks | **SUPPORTED for the manifest-declared set.** Expected-rank contribution completeness is **NOT ESTABLISHED** because fragment metadata is unauthenticated. |
| G3 | Ledger-relative single-service rollback freshness: recovery selects the latest commit preceding the verified admission append | Exact-record receipt checks, ordered-history path, four-case analysis, and live pinned-identity/cloned-ledger exercise | **SUPPORTED only conditional on** append-only service state and the deployed application contract supplying correct service-authenticated history. The client refuses missing/zero claims digests and non-contiguous indices; it cannot establish honest record values against a compromised service. Consistent service rollback remains outside the guarantee; comparator recovery/canonical incarnation are **NOT YET**. |
| G4 | Target attestation-gated membership; measured caller-submitted ledger records and IAM-authorised release | Admission records carry membership/evidence digests; two CPU TDX principals released `K_J`, and one IAM refusal was recorded | **SUPPORTED only for authenticating the submitted bytes/order and IAM authorisation.** The ledger does not validate evidence or bind it to key holders. Quote-to-key binding and attestation-gated release are **NOT YET**. |
| G5 | The baseline performs every integrity check SealPoint performs; five freshness acceptances isolate the absent anchor. Its sixth acceptance is an orthogonal long-lived-key case, not a necessary consequence of having no anchor. | 6 fairness tests; harness gate exits non-zero if the baseline ever fails an integrity attack | **SUPPORTED for integrity parity and the five freshness cases.** The key-schedule case demonstrates SealPoint's incarnation schedule only; an unanchored baseline could use a random per-run salt. |
| G6 | Operational failure is never counted as a refusal: a Cloud Storage 404 becomes a refusal, a transport failure does not | 13 tests plus an AST assertion pinning the lazy import. `keyrelease.py` applies the same split to `KeyReleaseRefused` versus `KeyReleaseUnavailable`, with its own tests. | **SUPPORTED** |

**FINDING-1, unresolved and deliberately not fixed.**
`QuorumAnchor.proven_prefix` groups members by their latest commit only, so it
detects ledger **truncation** but not **insertion**. Verified live during P1:
one member holding 14 records against the others' 13 produced no divergence.
This bounds what G3 may claim about a quorum and is a supervisor decision, not
a defect to patch silently.

Reproduce the SUPPORTED rows with:

```bash
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
```

---

## 3. Research questions (Section 8)

| RQ | Claim | Evidence | Status |
|---|---|---|---|
| **RQ1** | Commit-cost decomposition on the confidential instance | `results_raw/cloud_commit_gcp_v2.json` (five seeds, prefer it) and `cloud_commit_gcp.json` (three seeds): real H100 with confidential-compute ON, a real Cloud Storage bucket, and a live receipt-verifying `CCFAnchor` at `commit_epoch` 1. At five seeds: phase-one GPU to CVM 357.6 ms for 2 GiB (5,727 MiB/s); sealing 431.2 MiB/s single-threaded; upload 98.4 MiB/s serial against 939.8 MiB/s over sixteen streams; anchor append plus verify 642 ms in loop; end-to-end phase two 28.4 s for 2 GiB; training proxy 16.5 ms. Every term reproduces the three-seed run within about 10% **except the parallel upload, which differs by 2.3x**. | **SUPPORTED** |
| **RQ1-curve** | Steady-state overhead against per-rank state size, 1.00 to 18.07 GiB, under real FSDP | `results_raw/fsdp_overhead_size_curve_v6_gcp.json` from `scripts/size_curve.py`. **N=3 at 1.00 GiB, N=8 at 1.82, N=3 at each of the two larger**: **1.00 GiB (phase two 15.77 s, range 15.19 to 16.13; f 1.2656, range 1.2518 to 1.2835; crossover 188 s, per-run 181/182/201; overhead at 300 s 1.88%)**, 1.82 GiB (phase two 24.91 s, range 22.79 to 27.29; f 1.2671; crossover **305 s**, per-run 287/318/283/306/332/318/283/314), 6.80 GiB (85.28 s, 84.02 to 87.49; f 1.134; crossover 671 s), 18.07 GiB (221.74 s, 213.27 to 226.56; f 1.127, range 1.1224 to 1.1293; crossover 1739 s). Fit over eighteen runs: phase two = 12.01 s/GiB + 3.31 s fixed, r2 0.9986 (`fits.phase_two`; the n=15 fit this row carried until 2026-08-11, 12.02 s/GiB + 3.15 s at r2 0.9985, is superseded and no longer matches Section 8 or the table). | **SUPPORTED, and the verdict CHANGED 2026-08-08 in the system's favour.** The 3% target at a five-minute interval is **MET at 1.00 GiB in 3 of 3 replicates** (1.88%, crossover 188 s, margin 112 s to the target against a spread of only 20 s), **sat upon at 1.82 GiB** (3.05%, 305 s, 3 of 8 replicates inside), and **missed above**. So the target sets a **state-size ceiling near 2 GiB for the SEALED arm**, and the previous categorical reading, that no measured size meets it, is **WITHDRAWN and must not be restored**. The **PLAINTEXT arm also exceeds the target at 6.80 and 18.07 GiB** (3.53% and 8.44% at 300 s), so **at those two sizes** the miss belongs to the cadence and the state size rather than to confidentiality. **CORRECTED 2026-08-11 (findings COH-2, R2-02): this row previously said "so above 2 GiB", and that is FALSE and is where the sealed arm's ceiling got transferred onto the plaintext arm.** The plaintext arm is INSIDE the target at 1.00 GiB (0.87%, crossover 87 s) and at 1.82 GiB (1.32%, crossover 132 s), and nothing was measured between 1.82 and 6.80 GiB, so where the plaintext arm crosses 3% is **not established by this table**. An interpolation over the printed column may be stated in Section 8 next to the table and labelled as an interpolation; it must never be printed in the front matter as if measured. **1.82 GiB is the only one of the four sizes where the security property decides the outcome**: plaintext 1.32% with a 132 s crossover against sealed 3.05% and 305 s. **That claim is KEPT and is correct about the four measured sizes** (at 1.00 GiB both arms clear the target, at 6.80 and 18.07 both miss it), **and it is fragile, which the row must now say (finding RIG-02).** The eight per-run crossovers are 283.3, 283.3, 287.3, 305.7, 313.8, 318.1, 318.3 and 331.7 s, mean **305.18 s**, so the mean clears 300 s by **5.18 s, which is 1.7%**; and at the one size and cadence where the estimator was validated (18.07 GiB, a real 298 s interval) it read **2.5 to 4.0% high** against the steady-state figure and **1.5 to 3.6% high** against end-to-end wall clock. Dividing by a bias of that size moves the mean inside the target and the count of replicates inside from **3 of 8 to 4 of 8**, so 1.82 GiB is a **boundary this instrument cannot resolve, not a miss**. Do not restore an unhedged verdict there, and do not withdraw the claim either. Sealed over plaintext is 2.31x, 1.90x and 2.06x across the three sizes, so the ratio transfers where the difference does not. Both arms share one commit wrapper, so the ratio is a clean ablation while the absolute percentages are an upper bound on either pipeline (see S4). This reversed once under replication and has since survived it: over three runs the 1.82 GiB crossover read 296 s, two further runs moved it to 305 s, and **three more taken early in a fresh instance session reproduce 305.1 s against the first five's 305.2 s**, with five of eight now exceeding 300. The earlier caveat that part of the spread is **systematic** is **WITHDRAWN**: the baseline step correlates +0.099 with the crossover against +0.665 for phase two, and it enters only as the denominator of f, so it has the wrong sign to explain a high crossover. The spread is run-to-run variance, so further replication will not narrow it. One caveat stands: the fit's fixed term has read 4.78, 3.38, 3.83, 3.15 and 3.31 s at n=8, 10, 12, 15 and 18, so only its **sign** is replicated |
| **RQ1-model** | The overhead expression `(stall + phase_two*(f-1))/I` may be evaluated at intervals other than the one measured | **VALIDATED 2026-07-31.** Every published overhead is evaluated at I = 300 s, and no curve run used 300 s (real intervals 53, 110, 187 s). `results_raw/fsdp_overhead_1p5b_300s_gcp.json` ran at a real 298.3 s interval: predicted 16.73%, **measured 16.09% per contended interval**, a 4% discrepancy inside the input spread. Interval-independence of the inputs confirmed directly: phase two agrees to 2.6% and f to 0.5% across a 1.6x change in cadence, where the three runs at the shorter cadence span 6.2% among themselves. | **SUPPORTED**. Note the harness field `measured_overhead_pct_at_run_interval` is NOT overhead: it excludes the stall and reads 6.63% where wall clock says 14.62%. Never cite it |
| **M1** | Measurement integrity: the sealed arm's phase two is a whole phase two | **A DEFECT WAS FOUND AND FIXED 2026-07-31.** Phase two is timed by one `sched.drain()` after the step loop, so it is complete only when the last commit starts at the final step, i.e. when `steps % commit_every == 0`. The original 124m configuration (2200/1000) left 200 steps of loop and the drain caught only the tail: 12.04 s recorded against a 17.67 s upload span, which is impossible. It biases phase two LOW **and** f HIGH, both flattering, and the errors partly cancel. Caught by an independent measurement, not by inspection. Every affected file is retained in `results_raw/` and excluded from the curve by key, with the reason recorded in the output. | **RESOLVED**, and then found to be only half the condition: see M1b |
| **M1b** | The exact-multiple rule is sufficient for a whole drained phase two | **FALSE, found 2026-07-31 via rq1s.** `CommitScheduler` runs one commit at a time (`sealpoint/async_commit.py:144`) and `drain` waits for at most one handle (`:178`), so a whole phase two requires the request at the final step to be **accepted**, not merely to happen. Under saturation it can be refused while an earlier commit runs, and the drain then measures that commit's remainder: understated, exactly as in M1, and an exact step count does not prevent it. `scripts/drain_integrity.py` checks both conditions and exits non-zero. Over the nine runs behind the curve: 9 whole. Over the three quarantined ones: 3 partial, and one of those fails on the NEW condition despite an exact multiple, namely this project's first pilot run. | **RESOLVED**: both conditions gated mechanically, and `size_curve.py` now uses drain integrity rather than the harness's f-withheld flag to decide what enters the fit |
| **M2** | The commit interval a deployment configures is the interval it gets | **FALSE at the largest state.** At 18.07 GiB a commit's phase two is 222 s against an undisturbed 187 s interval, so the cadence is saturated, and because the cadence is requested in steps the interval stretches toward the commit it must contain (about 210 s in practice). Outcome then turns on the link: **one of three runs took all five requested commits, the other two took three**, discarding two snapshots each that the training thread had already paid a 22 to 24 s stall for. | **REPORTED as a security result**, not a performance footnote: RQ5's destruction bound against an adversary granting no notice is the commit interval, so the bound is the ACHIEVED interval and it varies between runs of one configuration |
| **X1** | The Cross-Check subsection reconciles the headline commit time against first principles | **IT DID NOT, until 2026-07-31.** The subsection stated the intent in two sentences and contained no arithmetic, while RQ1's own accounting was an algebraic identity: crypto minus chunking-saving is identically sealed phase two minus the plaintext upload span, so it re-derived the 0.2 s instrument agreement already reported in Setup. Replaced by a real reconciliation: the residual of each drain against the span of the commit that drain measured is 52.4 s for 18.073 GiB, implying **353 MiB/s**, against **348 MiB/s** for the seal pool benchmarked alone on synthetic shards. Summing both first-principles terms overshoots the observed phase two by 5.9%, in the direction that leaves nothing unaccounted for. | **SUPPORTED**, and the earlier sentence must not be restored |
| **RQ1a** | The price of misuse resistance (AES-256-GCM-SIV versus bare GCM) | **Measured on the SKU**: `results_raw/commit_cost_gcp.json`, 512 MiB over 32 shards, 5 reps, inside the trust domain. GCM-SIV 437.9 MiB/s against bare GCM 4128.7 MiB/s, a ratio of **9.43x**. Local runs gave 3.84x and 4.97x. The skeleton projected "up to roughly twice". | **SUPPORTED**, and the projection is wrong by a factor of about five. See the note below. |
| **RQ1b** | Phase-two sealing must use a persistent worker-process pool; a thread pool delivers nothing | The NEGATIVE half is confirmed on the SKU twice: 26 threads gave 0.914x of one thread with a SHA-256 control at 11.3x, and 0.967x against a control of 11.07x. The machine had headroom in both and the AEAD binding could not use it. **The POSITIVE half is REFUTED on this SKU.** `results_raw/seal_pool_cost_gcp.json`, 8 GiB in 1 GiB shards: one core 474.8 MiB/s, the shipped 24-worker pool **348.3 MiB/s, i.e. 0.73x one thread**, and a variant returning only a length while writing ciphertext into a shared output block 790.5 MiB/s, **worth 2.27x**. The cause is the pool's pipe, not the AEAD: every worker pickles its ciphertext back to the parent. | **SPLIT**: threads-are-useless SUPPORTED; the **5.07x warm-pool figure is REFUTED** at the shard sizes the pipeline now produces and must not be cited |

| **RQ1c** | The asynchronous plaintext rung is our implementation of the mechanism, and Section 8's ladder defends that choice as "reimplementing a published system faithfully enough to attribute its numbers to it is a different contribution from measuring what asynchrony costs" | **Measured 2026-08-08 against the artifact PyTorch ships.** `results_raw/fsdp_asyncsave_rung_124m_s4{a,b,c}_gcp.json`: `dcp.async_save` run as a fourth arm beside `train_only`, our async plaintext rung, and SealPoint, three times at 1.82 GiB inside one run each. Stall means over three runs: **`dcp.async_save` 665 ms** (644 to 702), **ours 2647 ms** (2620 to 2674), **SealPoint 2523 ms** (2517 to 2532). | **SPLIT, and both halves matter.** (a) **Sealing adds no stall THIS INSTRUMENT RESOLVES**: SealPoint is BELOW our plaintext rung in all three S4 runs with non-overlapping ranges, so the sealing burst, digests and manifest are paid in phase two. (b) **Our rung costs 3.8x the shipped artifact**, so it is an UPPER BOUND on asynchronous plaintext checkpointing and every absolute percentage in `tbl_size_curve` inherits that stall. The ratio between our two arms is unaffected because both carry it. **Phase two must NEVER be subtracted between our arms and `dcp_asyncsave`**: local staging with no upload against 18.9 s that includes a 1.82 GiB upload, which is the rule-4 hazard measured rather than asserted. Stall is comparable and is the only quantity reported. **CORRECTED 2026-08-11 (findings RIG-01, R2-06, RIG-08); this cell was STALER THAN THE MANUSCRIPT IT AUDITS on two counts, which is the R2-11 failure mode.** (i) It read "in every run", which is false across the whole artifact: over the twenty paired runs the sealed arm stalls below the plaintext one in **nineteen** and above it in the twentieth (`fsdp_overhead_1p5b_gcp.json`, sealed 25.62 s against plain 24.58 s), and the 18.07 GiB row's means are ordered the other way by 0.3%, 24.11 s sealed against 24.04 s plaintext. `sec:rq1` now states the claim as a resolution limit, not a zero, and adds two further bounds: dropping each arm's first commit reverses the ordering, and the plaintext arm's first commit costs 28 to 33% more than its remaining four in these three runs. **Do not restore "in every run" here or anywhere.** (ii) It quoted **163 ms** as `dcp_asyncsave`'s phase two and **a factor of 116**, and the manuscript has WITHDRAWN both: `arms_raw.dcp_asyncsave.phase_two_ms` holds four already-completed futures of 10 to 20 microseconds plus one real reading of 811.9 to 821.9 ms, so 163 ms is one reading divided by five and is not a duration. The figures the paper now uses are **0.82 s of local staging against 18.9 s, a factor of about 23** |
| **RQ1c-instrument** | Whether the CPU-inclusive process group `dcp.async_save` requires is itself expensive | **Asserted from one run, then REFUTED by two.** `s4a`'s `train_only` baseline read 76.81 ms against the curve's 53.19 to 54.92, and this was written up as the CPU backend costing 42 percent of step time and S4 being "its own island". `s4b` and `s4c` use the identical process group and give 53.75 and 53.68 ms. `s4a`'s three contention factors are 0.7575, 0.7999 and 0.9030, all below one, and a commit cannot make a training step faster than an undisturbed one, so the denominator is broken | **WITHDRAWN.** The rung may be read alongside the curve. `s4a`'s f and all derived quantities are DISCARDED; its stalls are kept, since a stall is timed on the training thread and does not depend on the baseline, and they agree with the other two within 1 percent on all three arms. Review-skill rule 1 names this failure exactly: a platform behaviour asserted from one run with no control |
| **RQ1-curve-repro** | Table 5's 1.82 GiB row is reproducible off its own instrument | **INDEPENDENTLY REPRODUCED** by `s4b` and `s4c`, which share almost nothing with the curve runs operationally: different day, different launcher, and the CPU-inclusive process group. Five-minute overhead 1.35 percent for the plaintext rung against the table's 1.32, and 3.09 percent for SealPoint against 3.05, with f agreeing to 0.8 and 0.4 percent | **SUPPORTED**, and this is the second validation of the overhead model after RQ1-model |

| **D10** | One checkpoint written at world size one loads at world size two | `resume_reshard_ws1to2_{handoff,load_rank0,load_rank1}_gcp.json`: one CPU/Gloo run, real Cloud Storage, 1.00 GiB state, 20 post-load steps | **SUPPORTED only for DCP load/trajectory with a test-double anchor.** Rank 0 received incarnation 2 and rank 1 incarnation 1; no post-load group commit ran. No GPU executes the drill, and duration is not a re-sharding cost. |
| **D10-gap** | Recovery admission is submitted independently by every rank | The live-anchor attempt submitted two admissions for one membership change and failed on the second non-successor epoch | **UNRESOLVED COMPOSITION GAP.** The implemented multi-rank caller does not realise the protocol's one group admission or distribute a common verified result. Closing it requires mechanism work and a verification decision; it is not dismissed as merely an entry-point issue. |
| **D11 (S1b)** | CPU TDX two-principal commit | Five sequential shared-ledger episodes in `distributed_commit_kms_n5_rep{1..5}_gcp.json`: two CPU-only TDX CVMs, live CCF, real bucket, one append per global commit, 32/32 shards, distinct IAM principals | **SUPPORTED as a commit component at N=5.** `key_release_attested` is false in all five; this is not GPU training, attestation-gated release, or composed recovery. |
| **D12** | Rollback freshness is only ever exercised by the adversarial harness | **REFUTED 2026-08-08 three times over, by accident.** Extending the drills to five episodes and to a changed world size broke three code paths, and in each the anchor refused a non-successor epoch before any state was accepted: `readmission_drill` opening every episode at epoch 0; `load_sealed` appending one admission per rank rather than per group (D10-gap); and the S1b launcher reading the epoch once, then per host | **SUPPORTED as evidence for G3.** Two of the three are instrumentation and are NOT findings about the design; the pattern is the finding, because an honest client with no adversary present made three different stale-epoch mistakes and the rule caught all three. Reported at `sec:eval-membership` under "The freshness rule refused three of our own mistakes" |

**RQ1b is the clearest case in this document of a projection entering a design and
then failing where it would run.** The 5.07x was measured on commodity hardware at
64 MiB shards; the pipeline now produces 1 GiB shards on a different SKU, and there
the same structure is slower than a single core. What survives is the reason
processes were chosen at all, which is that the AEAD binding holds the interpreter
lock, and that still holds. What does not survive is the factor. The fix is known,
measured, and **deliberately not implemented**, so no number in this paper benefits
from it: the unsealing path already writes in place and returns a length, and
sealing needs only an output block with 16 bytes of slack per shard.
| **RQ2** | Partial serial composition of provisioning, download, cryptography, and selected admission evidence | Included: unsealing, hashing, quote read, GPU evidence, key release, exact receipt verification. Excluded: anchor append, authenticated-history query, and re-sharding. Frozen arithmetic is original 75.4/283.1 s (27%) and pooled 33.5 s unseal, 49.6/257.4 s (19%). The retained script/derived JSON is stale; unsealing extrapolates a two-point 2/8 GiB fit. The largest timed recovery is 1.82 GiB. | **SUPPORTED only as two illustrative partial serial scenarios.** They are not a timed 21 GiB recovery, uncertainty interval, upper bound, or full recovery composition. |
| **RQ3** | Manifest verification scaling from 10² to 10⁴ shards, with a per-tensor versus per-shard granularity ablation | `results_raw/manifest_scaling.json` (local) and `manifest_scaling_gcp.json` (**inside the TDX trust domain**, confirmed by a quote read whose digest is in provenance). At 10⁴ shards in the trust domain, 5 reps: Merkle root 7.88 ms, manifest build with digest 19.06 ms, parse and verify 23.21 ms, against 96.36 ms to digest shard contents. **Both instance-hosted terms are now closed**: the fetch of a manifest from Cloud Storage plus its parse and digest check runs 36.6 ms at 10² shards and 94.3 ms at 10⁴, every rep digest-verified. | **SUPPORTED** |
| **RQ4** | Ten gated outcomes: eight single-service recovery refusals, one single-service key-schedule probe with no repeated pair, and one divergent-head comparator refusal; the baseline refuses 3/3 integrity attacks and accepts every freshness case, loading genuinely stale state in 3; **0/25 false refusals**, twenty in process and five against the live anchor | The frozen `results_raw/adversarial_results.json` predates this accounting repair: its legacy `attacks: 10` and `sealpoint_refused: 10` treat the successful nonce-safety outcome as a refusal because each record uses that Boolean for “adversary denied.” `results_raw/adversarial_results_accounting.json` records the deterministic nine-refusal/one-probe split and the source SHA-256 without changing or rerunning the retained experiment. The harness now emits the categories separately. Additionally, the **six attacks that manipulate only the object store were re-run against the LIVE CCF deployment and a real Cloud Storage bucket** (`results_raw/adversarial_live_gcp.json`): all six refuse with the same reason, zero false refusals. The remaining three single-service cases stay scoped to the in-process ledger: cloned-ledger state, client-side replay-challenge checking, and the key schedule; the separate comparator case also uses its stand-in. | **SUPPORTED at the stated scopes.** Timings remain protocol costs rather than anchor latencies; the live rerun covers only the six object-store cases. |
| **RQ5** | Fraction of a rank's state snapshot, sealed and uploaded inside the 30 s and 120 s notice windows | **Use `cloud_commit_gcp_v2.json`, not the first run.** With sixteen upload streams and five reps, a 21 GiB rank state evacuates **31.0% in 30 s with `anchored_within_window` false**, and **the whole state in 120 s with `anchored_within_window` true** (13 waves, last wave overshooting the 21 GiB target, so the raw fraction reads 100.6% and must not be quoted as a percentage above 100). The first run reported 7.74% and 38.69% with neither window anchoring, because its evacuation uploaded serially. | **SUPPORTED**, and the conclusion **changed sign** for the 120 s window: see the note below. |

**RQ1a is worse on the deployment hardware than on a laptop, and the paper
must say so.** The price of misuse resistance grows rather than shrinks when
measured where it will run: 3.84x and 4.97x locally, **9.43x on the
`a3-highgpu-1g`**. The reason is visible in the absolute rates. Bare GCM
reaches 4129 MiB/s on this Xeon because AES-NI and the carry-less multiply
path carry it, while GCM-SIV runs at 438 MiB/s, so the gap is a statement
about which of the two the platform accelerates rather than about the
algorithms themselves. That distinction matters for how the claim is worded:
this is the cost of misuse resistance **as implemented by `cryptography` on
this SKU**, and a hardware-accelerated GCM-SIV would narrow it. What cannot
survive is the skeleton's "up to roughly twice", which is wrong by a factor of
about five in the direction that hurts.

**RQ5 changed sign for the 120 s window, and this is the one result in the
campaign that a reader must not take from the earlier file.** The first
instance run uploaded shards one at a time inside the evacuation window, so
it concluded that neither notice window produced a recoverable checkpoint.
With the window uploading over sixteen streams, as any real evacuation would,
the 120 s preview window evacuates the whole 21 GiB rank state **and** gets
its manifest anchored, while the 30 s default window still does not. The
argument the paper draws from RQ5 has to become the sharper one it can now
support: the destruction bound is decided by which notice duration the
platform grants, and the 30 s default is the case where a rank loses its
work. Note also that the fraction is quantized to whole waves of 1.625 GiB,
so all five reps returned identical fractions; the rep-to-rep variation lives
in the achieved rate, not in the fraction.

### Baseline ladder (Section 8)

| Rung | Status | Note |
|---|---|---|
| 1. Plaintext DCP floor | **PARTIAL** | Corrected 2026-08-01; the previous wording, that nothing measures plaintext DCP as a timed baseline, is no longer true. A 64 MB DCP save IS measured on the instance (`ablations_gcp_bootdisk_n15.json`, `ablations_gcp_tmpfs_n15.json`) and Section 8 reports it, with the finding that it has no single value: 321 ms best-case to the boot disk against 35 ms to tmpfs, both heavy-tailed. What still does not exist is the **synchronous** `dcp_plain` arm at the curve's state sizes: the code implements it, but **0 of 16 overhead runs include it**, so the ladder's rung 1 is a micro-benchmark at 64 MB rather than a comparator at 1.82 to 18.07 GiB. The asynchronous plaintext rung, which is what every price-of-confidentiality number subtracts, is in all 16. |
| 2. Sealed-without-anchor comparator | **SUPPORTED** | `FreshnessFreeBaseline` in the harness; fairness gated. |
| 3. Full SealPoint | **SUPPORTED** | security and performance both, after the instance runs |
| 4a. GCM-SIV versus bare GCM | PENDING INSTANCE | implemented; local numbers exist |
| 4b. 30 s versus 120 s notice | **SUPPORTED** | both windows measured on the instance |
| 4c. Synchronous versus asynchronous sealing | **SUPPORTED** | `sealpoint/async_commit.py` exists with its own tests, and `cloud_commit.py` measures the overlap. The stall falls from roughly 200 ms to roughly 20 ms at a 64 MB commit while total wall clock is unchanged. The earlier claim in this document that no asynchronous path existed was wrong. |
| 4d. Manifest granularity | **SUPPORTED** | `manifest_scaling.py --ablation-shards`; results in `manifest_scaling.json`. Scoped: granularity is modelled by shard count and size, not by a second manifest schema. |
| 4e. Anchor on the commit path versus batched | **SUPPORTED, size-conditional** | `bench/ablations.py`, `results_raw/ablations.json`. Batching four saves under 7% against the local double at 64 MB, about 47% if the CCF append is substituted at that size, and about 1.8% at a 2 GiB commit where the append is only 2.4% of the total. The conclusion holds at the sizes this system targets; the condition must be stated. |
| 5. Named recent SOTA | **NOT YET** | PLAYBOOK Stage 4 requires a named recent SOTA rung. Nothing in the artifact runs a competitor system. This is now the largest single gap in the evaluation. |

---

## 4. Abstract and skeleton expected results

| # | Claim | Status | Why |
|---|---|---|---|
| A1 | "asynchronous sealing to hold checkpoint overhead below 3 percent of throughput" | **SUPPORTED, size-conditional** | **Updated 2026-08-11 (finding R2-11); this cell read PARTIAL and said the below-3-percent figure was "not yet demonstrated", which the S5 campaign closed on 2026-08-08 and which was weaker than the abstract it audits.** At a five-minute interval, from `fsdp_overhead_size_curve_v6_gcp.json` and as printed in `tbl_size_curve`: **1.00 GiB 1.88%, met in 3 of 3 replicates**; 1.82 GiB 3.05%, on the boundary with 3 of 8 inside and the fragility recorded in RQ1-curve; 6.80 GiB 6.71% and 18.07 GiB 17.39%, both missed. So the claim holds as a **state-size ceiling** and not as a property of the mechanism, and it must never be quoted without its state size and its interval. |
| A2 | "freshness verification to add under 10 percent to a recovery dominated by VM provisioning" | **REFUTED** | See RQ2. Both sides are now measured: the cryptographic term is near 53 s and provisioning is 83 s (n=5), so a tenth of the recovery is about 15 s and unsealing alone exceeds it. The projection fails on arithmetic, not for want of data. |
| A3 | "the adversarial harness to demonstrate refusal of every injected rollback that the encrypted-but-freshness-free baseline accepts" | **SUPPORTED (scoped) for rollback cases.** | Eight single-service cases and the separate divergent-head case refuse; the ninth single-service outcome is a nonce probe with no repeated pair, not a refusal. **Twenty-five honest recoveries produced no false refusal, twenty in process and five against the live anchor (0/25).** Six object-store cases were re-run against live CCF and a real bucket and refuse identically; the remaining single-service cases and comparator case stay scoped as Section 8 states. |

---

## 5. Implementation and deployment claims (Section 7, Section 10)

| # | Claim | Evidence | Status |
|---|---|---|---|
| I1 | The DCP integration wraps `FileSystemWriter` and `FileSystemReader`, and DCP never learns that sealing happened | `sealpoint/storage.py`; `dcp_roundtrip_test.py` incl. bit-identical tensor recovery and no plaintext left in staging | **SUPPORTED** |
| I2 | Pool-sealed ciphertext is byte-identical to serially sealed ciphertext | `sealpool_test.py`, 9/9 shards match | **SUPPORTED** |
| I3 | Building the artifact changed the design twice | `docs/notes.md` "Design bug #3"; two strict regression tests; the harness scenario promoted out of `KNOWN_GAP_SCENARIOS` | **SUPPORTED** |
| I4 | Section 7's LoC figures ("security core is 1024 lines"; "test suite, harness, and benchmarks together come to 3473 lines") | `wc -l` on 2026-07-30: security core **3076** lines across `sealpoint/*.py`; tests, harness and benchmarks **8295**. | **STALE, re-measure before submission.** The tree roughly tripled. Do not hand-adjust; re-run the count and re-derive the breakdown. |
| I5 | Section 7's "The suite is 109 tests" | Full collection today is **210**. | **STALE, re-measure**, and state the collection command, since pytest's default collection misses the `*_test.py` files. |
| D1 | The freshness anchor is a self-hosted CCF or Nimble ledger on three `n2d` SEV-SNP CVMs, with its service identity pinned in the worker | **Deployed and validated (P1).** CCF 7.0.10 from the Azure Linux RPM, a JavaScript application in `ccf_app/`, three nodes across three zones, `set_js_app` governance, and `_verify_against_pinned_identity` implemented with CCF's own `ccf.receipt` primitives. Scripts `30b` and `31` through `38`. | **SUPPORTED (scoped)**: the anchor nodes are **not hardware-attested**. CCF ran in virtual platform mode because Google Cloud exposes no tenant-settable `HOST_DATA`, so a measurement there would identify Google's firmware rather than our code. |
| D2 | Anchor append latency "expected in the tens of milliseconds" | Measured. Three-node single service: append to committed 200.5 ms, receipt available 98.7 ms, verification 1.86 ms, so about **301 ms** for a receipt-verified anchored commit. A quorum across three independent services: **908 ms**. In-loop against a single node during RQ1: **658 ms**. | **SUPPORTED**, but the paper's "tens of milliseconds" is **wrong by an order of magnitude** and must be rewritten. The 301 ms and 658 ms figures are not directly comparable and must be reconciled before either is quoted as *the* anchor latency. |
| D3 | The anchor costs roughly USD 0.5/hour for three SEV-SNP CVMs | Observed spend across P1 and P6 was about USD 4 total, consistent with the estimate, but no itemized billing export was pulled. | **SUPPORTED (weakly)** |
| D4 | Attestation-gated key release: Google Cloud Attestation (TDX quote plus GPU attestation) then Workload Identity Pool then Cloud KMS allow policy | **Built and validated in a descoped form (P6).** `sealpoint/keyrelease.py` and `sealpoint/attestation.py`, 51 tests, scripts `50` through `53`. Two principals each unwrapped `K_J` and matched the pinned digest; one was refused with `granted: false` in the KMS Data Access log; both instances produced a genuine 8000-byte TDX Quote v4. | **SUPPORTED (scoped)**, and the scope is the point: the principal is an **ordinary service account authorized by IAM**. The chain from quote to key is **not** built, for three documented platform reasons. C1's "each key released only to an attested domain" remains **unsupported**. |
| D5 | Cross-zone placement of the anchor mitigates its own state-continuity recursion | A design argument; `30_create_anchor.sh` implements the placement, and P1 ran three zones. `independent_domains` reports **1**, which is the truth for three zones of one provider. | **SUPPORTED (scoped)** as a placement, not as independence |
| D6 | While the latest anchored manifest and all named objects remain available, the achieved commit interval τ bounds forced-recovery progress loss plus interrupted phase two | Analytic | **SUPPORTED (conditional).** Deletion of all anchored state is unbounded availability loss; no unconditional τ/2 claim remains in Paper A. |
| D7 | Two distinct CPU VM identities coordinate one commit | **New.** `results_raw/distributed_commit_gcp.json`: `distinct_hostnames` true, `distinct_instance_ids` true, `anchor_realization` `CCFAnchor`, `anchor_appends_by_rank` `[1, 0]`, cross-rank recovery reconstructing 32 of 32 shards. | **SUPPORTED for distinct VM identities and the commit path.** The file retains neither a same-instance quote nor an API confidential-mode flag. `distinct_key_principals` is **false**: `key_source` was `bench`, not `kms`, so this run is not evidence about key release. **REPORTED IN THE PAPER 2026-08-07** at `sec:eval-membership`, having been measured and unreported since 2026-07-31. |
| D8 | A worker is evicted and a replacement is admitted, against the live anchor and the real bucket | **New to this document, measured 2026-07-31.** `results_raw/readmission_live_gcp.json`: membership `[w0,w1]` to `[w2-new,w1]`, epoch 0 to 1, incarnation 13 (the admission record's own ledger index), 16 of 16 shards recovered under the prior incarnation's key, `new_incarnation_key_isolated` true, `resumed_committed` true, manifest catch-up 1586.8 ms, resume commit 663.8 ms, wall 6007.1 ms, `anchor_realization` `CCFAnchor`, real GCS store. Driver `scripts/provision/61_readmission_live.py`. | **SUPPORTED (scoped)**, and the scope is three-fold. `joining_worker.verified` is **false**: a genuine TDX measurement read through configfs-tsm at euid 0, recorded but never submitted to a third-party verifier. Membership is a tuple of **names on one instance**, so this run does not establish distinct hosts; D7 establishes distinct VM identities but not same-instance TDX attestation. Membership size is 2 before and after, so **no re-sharding onto a changed world size** is exercised. `attestation_ms` and `key_release_ms` are **null**: those stages are not timed by the current driver. **N=1.** **REPORTED IN THE PAPER 2026-08-07** at `sec:eval-membership`. **SUPERSEDED 2026-08-08 by D8-n5 below; the paper now reports the five-episode set.** |
| **D8-n5** | Logical membership-name transition, with previously null stages timed | `readmission_live_n5_summary_gcp.json` plus five replicate files. Five **sequential shared-ledger episodes** on one confidential A3, with distinct job identities and incarnations **38, 41, 44, 47, 50**. Means/ranges remain as frozen in Paper A. | **SUPPORTED as a logical name transition on one A3, not eviction to another VM or an independent episode set.** Membership size stays two; no changed-world-size load occurs. Evidence halves remain unequal and unbound. |
| **D8-refusal** | Freshness refusals happen only when an adversary causes them | **REFUTED, and in the system's favour, 2026-08-08.** The first attempt at the five episodes produced one usable episode and four refusals, each `AnchorUnavailable` with the service's own message `commit epoch 0 is behind the ledger max 1`. Cause was the drill's setup step, which opened every episode at epoch 0 because it had been written against a fresh ledger, while re-admission advances the epoch by design. Fixed in `sealpoint/bench/readmission.py` by reading `latest_epoch_hint()` for the base epoch, floored at 0 so a fresh ledger behaves exactly as before | **SUPPORTED as evidence for G3.** The anchor declined a commit at a superseded epoch from an **honest client with no adversary present**, outside the RQ4 harness, on a path nobody designed as an attack. The aggregation gate also refused to publish a mean over the partial set, which is the reporting discipline working. Both facts are now in `sec:eval-membership` |
| D9 | The GPU half of admission evidence exists and is verified, not asserted | `results_raw/gpu_attestation_gcp.json`: NVIDIA's local verifier accepts this H100 in **3 of 3** replicates over fresh challenges, **1522.7 ms mean, 1501.4--1563.1 ms range**. The verifier fetches signed reference integrity manifests, but retained data do not isolate fetch from local verification. | **SUPPORTED as an uncached total only.** The cause of the latency and the benefit of caching are not isolated. The TDX/GPU halves are unbound and authorise no key release. In the corrected partial RQ2 composition the GPU mean contributes to both bars: 283.1 s original and 257.4 s pooled, or 27% and 19%. |

---

## 6. Open items this audit surfaced

Ordered by how much they would hurt if a reviewer found them first.

1. **No named-SOTA rung.** PLAYBOOK Stage 4 requires one; the ladder has
   five rungs and none is a competitor system. This is now the single
   largest evaluation gap, having overtaken the async-sealing gap that
   topped the previous compilation and has since been closed.
2. ~~**Section 7's LoC and test counts are stale.**~~ **CLOSED IN PAPER A,
   2026-08-26:** volatile counts were removed rather than refreshed without a
   release snapshot.
3. **"Anchor append in the tens of milliseconds" is wrong** (D2). The
   measured figures are 301 ms, 658 ms, and 908 ms depending on the
   configuration. Rewrite the sentence, and reconcile the three before
   quoting one.
4. **RQ2's gap is no longer a missing rate; it is a missing recovery.**
   Corrected 2026-08-11 (finding R2-11): this item read "the only unmeasured term
   left is the object-store read rate", which `download_rate_gcp.json` closed on
   2026-07-31 at 172.6 MiB/s serial. Provisioning is 83 s (n=5). Every rate in the
   composition is measured, and the paper states the 19 to 27% share. What does
   not exist is a **timed recovery of the state size the share is quoted for**:
   the 21 GiB figures are arithmetic over four rates plus two constants, the
   unsealing term is a two-point fit extrapolated onto larger shards, and the
   largest recovery timed end to end is 1.82 GiB. Closing this needs cloud budget.
5. **A1's "below 3 percent" is MET at 1.00 GiB, and the earlier refutation is
   withdrawn as categorical.** The 3% crossover is **188 s at 1.00 GiB over three
   runs**, 305 s at 1.82 over eight, 671 s at 6.80, and 1739 s at 18.07. So at a
   five-minute interval the target is met at 1.00 GiB (3 of 3 replicates inside),
   sat upon at 1.82 GiB (3 of 8 inside), and missed above: a **state-size ceiling
   near 2 GiB for the sealed arm**, not a universal miss. The scope still matters:
   the **plaintext arm also misses at 6.80 and 18.07 GiB**, 3.53% and 8.44% at
   300 s, so **at those two sizes** the miss is about how much state moves how
   often, and **1.82 GiB is the only size of the four where the security property
   decides the outcome**, by a margin the instrument cannot resolve (see RQ1-curve
   for the 5.18 s margin and the estimator bias). Corrected 2026-08-11 (findings
   COH-2, R2-02): this item read "so above 2 GiB the miss is about how much state
   moves how often", which the plaintext column refutes at 1.82 GiB (1.32%,
   crossover 132 s). Nothing was measured between 1.82 and 6.80 GiB. The 1.00 GiB point
   also settled the mechanism question: **f PLATEAUS at 1.2656 against 1.2671 at
   1.82 GiB**, so the crossover keeps falling rather than flattening into a floor,
   and the v5 fit's projection of 197 s came in at 188 s measured.
6. **FINDING-1** bounds what the fail-closed comparator detects; it is no longer
   used as evidence for successful G3 recovery. Canonical incarnation and
   successful multi-service recovery remain unresolved mechanism decisions.
7. **The attested link in D4 does not exist** and cannot be built on a bare
   TDX VM on this platform. Either scope C1 down to IAM-authorized release
   or move to Confidential Space. Never describe the current release as
   attested; a test in `attestation.py` enforces that the word cannot reach
   provenance.
8. **Plaintext DCP floor is still unbenchmarked** (ladder rung 1).
9. **Local microbenchmark numbers vary run to run** (the SIV/GCM ratio is
   3.84x and 4.97x on identical commands). Quote a range, never one local
   run.
10. **`results_raw/cloud_commit.json` is a local run**, not an instance run,
    and must never be cited as an RQ1 or RQ5 result. The instance files are
    the `*_gcp*.json` ones.
11. **Reps.** The first instance run used three seeds and one RQ5 rep; the
    second raised both to five. Prefer the `_v2` files where they exist and
    check each file's own caveats block, which states its reps.
12. **Cloud Storage parallel-upload throughput is unstable across runs**
    (402 versus 940 MiB/s, same instance, same bucket, same sixteen
    streams). Any claim resting on it, including RQ2's download term and
    RQ5's evacuated fraction, inherits that spread. More reps will not fix
    it, since the variation is between runs rather than within one; the
    honest treatment is a range.
13. **Reading a TDX quote needs local root**, because the configfs-tsm
    report entry is a directory created under a root-owned configfs. This
    is not a Google Cloud permission. A bench that wants to certify its own
    trust domain must run privileged, and an unprivileged failure to read a
    quote says nothing about whether the hardware is confidential.

---

## 7. Regenerating this matrix

Everything in the SUPPORTED rows that does not need Google Cloud:

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
python -m sealpoint.adversarial.harness
python -m sealpoint.bench.commit_cost --mb 64 --shards 8 --reps 5
python -m sealpoint.bench.manifest_scaling --reps 5
python -m sealpoint.bench.ablations
python scripts/probe_seal_parallelism.py
```

The instance rows need `scripts/provision/` and an approved GPU quota; the
exact commands that produced each `*_gcp*.json` file are recorded in
`docs/HANDOFF_two_instance.md`. The NOT YET rows need code that does not
exist.
