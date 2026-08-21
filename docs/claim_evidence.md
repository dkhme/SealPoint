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

### What moved on 2026-08-11 (audit pass, no new measurement)

The cells below were **weaker or staler than the manuscript they audit**, which is
the one failure mode that makes this document worse than having none (finding
R2-11). A stale row here is not a harmless lag: this file is the Rule 7
instrument, so a reviewer who checks the paper against it and finds the paper
claiming more is entitled to disbelieve the paper. Corrected:

| Cell | Was | Now |
|---|---|---|
| RQ2 row, and the RQ2 bullet in the NOT YET list | "NOT YET as a ratio"; "what remains unmeasured is the object-store **read** rate alone" | the read rate was measured 2026-07-31 (`download_rate_gcp.json`); the ratio is stated in the paper as 19 to 26%, as **arithmetic over four measured rates plus two constants** on a **configured** 21 GiB state |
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
  performed.** The 19 to 26% is `scripts/rq2_ratio.py` arithmetic over four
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
| G1 | State confidentiality: sealed shards leak no plaintext; no `(key, nonce)` pair ever seals two plaintexts, including across crash-forced re-execution | 22 tests; harness `nonce_harvest_crash_between_upload_and_anchor` proves no repeat across 14 sealed objects, while the comparator reuses 2 pairs | **SUPPORTED** |
| G2 | State integrity and set-completeness: any modification, any missing shard, any cross-checkpoint mix-and-match is detected before recovered state reaches the training loop | 29 tests incl. exhaustive single-bit-flip over a whole ciphertext, hand-computed Merkle known-answers, CVE-2012-2459 promotion-versus-duplication; harness refuses all 3 integrity attacks | **SUPPORTED** |
| G3 | Rollback freshness: a checkpoint accepted at recovery is the most recently committed one | 24 tests incl. the Section 6 four-case analysis; harness refuses rollback-by-1, rollback-by-4, replayed manifest, cloned ledger, replayed admission receipt. **P1 additionally exercised the pinned-identity and cloned-ledger refusals against a live CCF 7.0.10 service identity**, not only against the test double's identity model. | **SUPPORTED**, with FINDING-1 outstanding (below) |
| G4 | Attested membership: only attested workers obtain the sealing key; membership changes are recorded so composition cannot be equivocated | 15 protocol tests. The deployment realization is now built (P6): two distinct principals each released `K_J` from Cloud KMS on two TDX instances, one was refused at the IAM layer, and both produced a real TDX quote. | **SUPPORTED (scoped)** and the scope matters: the release is authorized by **IAM, not by attestation**. See D4. |
| G5 | The freshness-free comparator is fair: it performs every integrity check SealPoint performs and differs only in having no anchor, so the gap is attributable to the anchor | 6 fairness tests; harness gate exits non-zero if the comparator ever fails an integrity attack | **SUPPORTED** |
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

| **D10** | A checkpoint written at one world size loads at another, so DCP load-time re-sharding is exercised outside the degenerate case | **Measured 2026-08-08 (item S6).** `results_raw/resume_reshard_ws1to2_{handoff,load_rank0,load_rank1}_gcp.json`. New `--phase save/load` mode in `bench/resume_train.py`: commit written at world size 1, read at world size 2, real Cloud Storage bucket, 1.00 GiB state, 20 post-recovery steps. Recovered vs live mean abs loss difference **4.8e-08** (float32 rounding); fresh control **3.4e-02**, a separation of about **7e5**; **world-size control 9.5e-08 mean, 9.5e-07 max**, so the recovered-vs-live difference is SMALLER than the world size's own effect | **SUPPORTED as CORRECTNESS ONLY.** The duration is NOT a re-sharding cost and is not reported as one: confidential collectives run 2 to 3 orders of magnitude slower (P8), so any multi-rank timing measures the interconnect. Collectives run on **CPU** because NCCL requires one GPU per rank ("invalid usage" when two ranks share one device) and a confidential A3 carries exactly one; re-sharding depends on world size and state-dict layout, not device. **Anchor is the test double**, for the reason in D10-gap. The eviction direction, larger world size down to smaller, is NOT exercised. **REPORTED IN THE PAPER 2026-08-08** at `sec:eval-reshard` |
| **D10-gap** | Recovery may be entered independently by every rank | **REFUTED 2026-08-08, found by the first experiment that ever changed the world size.** `load_sealed` calls `recover()` unconditionally and `recover()` unconditionally appends an `AdmissionRecord` at `pre_read + 1`, so at world size 2 TWO admissions are submitted for ONE membership change. The live-anchor run failed with `AnchorUnavailable` on the second rank; the service refusing a non-successor epoch is correct behaviour | **GAP, in the entry point and not the protocol.** `05_design_recovery` specifies ONE admission per recovering group; the code performs one per calling rank, which is indistinguishable at world size 1. **NOT FIXED**, deliberately: the fix belongs in the security-critical recovery path and needs the group's admission performed once with its epoch and incarnation carried to the other ranks, plus an explicit decision on whether every rank verifies the receipt itself or relies on the appending rank's verification. That is a protocol question, recorded in `sec:eval-reshard` rather than patched in haste |
| **D11 (S1b)** | The two-trust-domain commit with DISTINCT key principals, replicated | **MEASURED 2026-08-08 at N=5.** `results_raw/distributed_commit_kms_n5_rep{1..5}_gcp.json`. Two Intel TDX CVMs, `sealpoint-w1a` running as `sealpoint-worker-a` and `sealpoint-w1b` as `sealpoint-worker-b`, TDX confirmed on both (`tdx_guest` in cpuinfo, `tdx: Guest detected` in dmesg, configfs-tsm present). Live `CCFAnchor`, real bucket, commit epochs 17 to 21. **Every gate true in every episode**: world_size 2, distinct_ranks, distinct_hostnames, distinct_instance_ids, one_anchor_append_per_commit, one_commit_epoch_across_ranks, cross_rank_recover_matches, key_released_every_rank, **distinct_key_principals**, committed, 32/32 shards. Ten KMS releases, mean **137.6 ms**, range 120.0 to 158.3 | **SUPPORTED at N=5**, and D8's `distinct_key_principals: false` caveat is now closed by a separate replicated drill rather than argued away. `key_release_attested` is **false in all five** and must stay so: release is authorized by IAM, not by an attestation. Three failures on the way, all recorded: a single shared ciphertext refused because `effective_aad` binds the wrap to the job id (design working, five wraps now generated and wrapped INSIDE the CVM so K_J's plaintext never left the trust domain); a stale commit epoch when the launcher read it once for five episodes; and a flaky multi-host rendezvous when all five episodes reused one master port, fixed by a per-episode port. **REPORTED IN THE PAPER 2026-08-08** at `sec:eval-membership` |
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
| **RQ2** | Recovery decomposed into provisioning, download, attestation, key release, verification, re-sharding, with cryptographic additions under 10% of the total | **Every rate in the decomposition is now measured (updated 2026-08-11, finding R2-11; this cell previously said the object-store read rate was still outstanding, which stopped being true on 2026-07-31).** Key release 0.3 s cold and 0.11 s warm, quote read 0.08 s, receipt verification 1.86 ms, VM provisioning 83 s (n=5, `provisioning_time_gcp.json`), object-store **read** 172.6 MiB/s serial (`download_rate_gcp.json`, and concurrency is worth 0.92x on reads against 5.7x on writes). `results_raw/rq2_recovery_ratio_measured_read_gcp.json` composes them: the cryptographic share is **19 to 26%** across the two compositions, against the under-10% target, and the target fails on arithmetic rather than for want of data. **What the figures are NOT is a measurement of a recovery.** `scripts/rq2_ratio.py` line 84 is `total = provision_s + download_s + crypto_s`, pure arithmetic over **four measured rates plus two constants**, applied to a **configured** 21 GiB state; `results_raw/unseal_rates_gcp.json` carries its own `_warning`, "ARITHMETIC, not measured. Assumes the marginal rate holds to this size", and its unsealing term is a two-point fit over 2 and 8 GiB at 64 MiB shards extrapolated onto the pipeline's 1 GiB chunks. The largest recovery **timed end to end** is 1.82 GiB in 20.3 s. | **SUPPORTED as a bound composed from measured rates; NOT a timed recovery at that state size.** The ratio is stated in the paper with the composition named. The residual gap is a timed 21 GiB recovery, which needs cloud budget and is not scheduled. Note the wording rule: a 34.55 GiB state **was** recovered byte-exactly (Section 8), so write "the largest recovery **timed** end to end", never "performed". |
| **RQ3** | Manifest verification scaling from 10² to 10⁴ shards, with a per-tensor versus per-shard granularity ablation | `results_raw/manifest_scaling.json` (local) and `manifest_scaling_gcp.json` (**inside the TDX trust domain**, confirmed by a quote read whose digest is in provenance). At 10⁴ shards in the trust domain, 5 reps: Merkle root 7.88 ms, manifest build with digest 19.06 ms, parse and verify 23.21 ms, against 96.36 ms to digest shard contents. **Both instance-hosted terms are now closed**: the fetch of a manifest from Cloud Storage plus its parse and digest check runs 36.6 ms at 10² shards and 94.3 ms at 10⁴, every rep digest-verified. | **SUPPORTED** |
| **RQ4** | Ten gated attacks refused; the comparator refuses 3/3 integrity attacks and accepts every freshness attack, loading genuinely stale state in 3; **0/25 false refusals**, twenty in process and five against the live anchor (corrected from 0/20 on 2026-08-11, finding R2-11: the paper and `tbl_attacks` both report twenty-five honest recoveries) | `results_raw/adversarial_results.json`: `attacks: 10`, `sealpoint_refused: 10`, `false_refusal_rate: 0.0`, `outcomes_match_documentation: true`. **The earlier "9/9" in this document was a transcription error; the artifact and the paper both say ten.** Additionally, the **six attacks that manipulate only the object store were re-run against the LIVE CCF deployment and a real Cloud Storage bucket** (`results_raw/adversarial_live_gcp.json`): all six refuse with the same reason, zero false refusals. The other four stay scoped to the in-process ledger for **four different reasons, corrected 2026-08-11 (finding COH-7) from the single reason this cell used to give**: the cloned ledger and the anchor rollback do manipulate ledger state, which a real service exists to prevent; the replayed admission receipt is defeated by the client-side challenge rather than by any property of the ledger; and the nonce harvest targets the key schedule. We claim nothing more for any of the four. | **SUPPORTED**, and the scope is now narrower than it was: timings remain protocol costs rather than anchor latencies, but the refusals are no longer only against a test double. |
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
| A3 | "the adversarial harness to demonstrate refusal of every injected rollback that the encrypted-but-freshness-free baseline accepts" | **SUPPORTED (scoped)** | Ten of ten refused. **Twenty-five honest recoveries produced no false refusal, twenty in process and five against the live anchor (0/25; corrected from 0/20 on 2026-08-11, finding R2-11: `adversarial_live_gcp.json` `honest_control` has trials 5 and false_refusals 0, and both the paper and `tbl_attacks` report twenty-five).** Scope unchanged: six of the ten were re-run against the live CCF deployment and a real bucket and refuse identically; the other four stay scoped to the in-process ledger for four different reasons, which `sec:rq4` states. |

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
| D6 | The commit interval τ is a security parameter; expected progress loss per eviction is τ/2 | Analytic | **SUPPORTED (analytic)** |
| D7 | Two confidential VMs form two trust domains that coordinate one commit | **New.** `results_raw/distributed_commit_gcp.json`: `distinct_hostnames` true, `distinct_instance_ids` true, `anchor_realization` `CCFAnchor`, `anchor_appends_by_rank` `[1, 0]`, cross-rank recovery reconstructing 32 of 32 shards. | **SUPPORTED**. `distinct_key_principals` is **false**: `key_source` was `bench`, not `kms`, so the ranks held no distinct principals and this run is **not evidence about key release**; the two-domain release is evidenced by P6. **REPORTED IN THE PAPER 2026-08-07** at `sec:eval-membership`, having been measured and unreported since 2026-07-31. |
| D8 | A worker is evicted and a replacement is admitted, against the live anchor and the real bucket | **New to this document, measured 2026-07-31.** `results_raw/readmission_live_gcp.json`: membership `[w0,w1]` to `[w2-new,w1]`, epoch 0 to 1, incarnation 13 (the admission record's own ledger index), 16 of 16 shards recovered under the prior incarnation's key, `new_incarnation_key_isolated` true, `resumed_committed` true, manifest catch-up 1586.8 ms, resume commit 663.8 ms, wall 6007.1 ms, `anchor_realization` `CCFAnchor`, real GCS store. Driver `scripts/provision/61_readmission_live.py`. | **SUPPORTED (scoped)**, and the scope is three-fold. `joining_worker.verified` is **false**: a genuine TDX measurement read through configfs-tsm at euid 0, recorded but never submitted to a third-party verifier. Membership is a tuple of **names on one instance**, so this run does not establish two trust domains; D7 does. Membership size is 2 before and after, so **no re-sharding onto a changed world size** is exercised. `attestation_ms` and `key_release_ms` are **null**: those stages are not timed by the current driver, which is what plan item S1 fixes. **N=1.** **REPORTED IN THE PAPER 2026-08-07** at `sec:eval-membership`. **SUPERSEDED 2026-08-08 by D8-n5 below; the paper now reports the five-episode set.** |
| **D8-n5** | The same drill, replicated, with the two stages D8 recorded as null now timed | **Measured 2026-08-08 (item S1a).** `results_raw/readmission_live_n5_summary_gcp.json` plus `readmission_live_n5_rep{1..5}_gcp.json`. Five independent episodes against one live CCF service and the real bucket. Distinct job identities and distinct incarnations **38, 41, 44, 47, 50**, stepping by the three appends an episode makes. Means with observed ranges: **TDX quote 34.1 ms** (33.8 to 34.5), **GPU attestation 1541.5 ms** (1498.8 to 1574.9), **manifest catch-up 1306.5 ms** (1214.9 to 1514.1), **resume commit 759.6 ms** (635.8 to 844.6), **wall 5.63 s** (5.30 to 5.85). | **SUPPORTED at N=5.** All four gates held in EVERY episode: membership changed, epoch advanced, new-incarnation key isolated, resumed committed, and 16 of 16 shards recovered every time. D8's null `attestation_ms` is now filled; `key_release_ms` is the **bench stand-in at 0.015 ms and is NOT a KMS release**, labelled as such in the artifact. The evidence halves remain of **unequal strength and unbound**: the TDX half is genuine hardware bound to a fresh challenge but not third-party verified (no PCS collateral), the GPU half succeeded 5/5 and IS verified against NVIDIA reference values. D8's other two scopes stand unchanged: names on one instance, and size 2 before and after so no re-sharding. **REPORTED IN THE PAPER 2026-08-08** at `sec:eval-membership` |
| **D8-refusal** | Freshness refusals happen only when an adversary causes them | **REFUTED, and in the system's favour, 2026-08-08.** The first attempt at the five episodes produced one usable episode and four refusals, each `AnchorUnavailable` with the service's own message `commit epoch 0 is behind the ledger max 1`. Cause was the drill's setup step, which opened every episode at epoch 0 because it had been written against a fresh ledger, while re-admission advances the epoch by design. Fixed in `sealpoint/bench/readmission.py` by reading `latest_epoch_hint()` for the base epoch, floored at 0 so a fresh ledger behaves exactly as before | **SUPPORTED as evidence for G3.** The anchor declined a commit at a superseded epoch from an **honest client with no adversary present**, outside the RQ4 harness, on a path nobody designed as an attack. The aggregation gate also refused to publish a mean over the partial set, which is the reporting discipline working. Both facts are now in `sec:eval-membership` |
| D9 | The GPU half of admission evidence exists and is verified, not asserted | **NEW, measured 2026-08-08.** `results_raw/gpu_attestation_gcp.json`, driver `scripts/provision/64_gpu_attestation.py` over `sealpoint/gpu_attestation.py`. NVIDIA's local GPU verifier accepts this H100 in **3 of 3** replicates, each over a fresh 32-byte challenge: **1522.7 ms mean, range 1501.4 to 1563.1, stdev 35.0**, with `golden_measurements_matched` and `revocation_checked` true in every replicate, at euid 1001 (the GPU half needs no root, unlike the TDX quote). Before this the artifact had **no GPU attestation code at all**, while Section 5 specified admission as a quote with the GPU result bound into it and Section 7 claimed NVIDIA tooling was used. | **SUPPORTED**, with three boundaries that must travel with the number. It is the **uncached** path: the cost is dominated by fetching signed reference integrity manifests over the network, so a caching deployment pays less. The two halves are **not bound**, which is what the admission predicate needs, so obtaining both is not satisfying it. It **authorizes no key release**, and D4's boundary is unchanged. Note also that the verifier is `nv-local-gpu-verifier`, which NVIDIA has deprecated with end of support on 2026-09-15 in favour of a C++ SDK; the measurement stands, the tool has a shelf life. Consequence for RQ2: the evidence path is about **1.9 s** and not the under half a second the other terms implied, which was an artifact of measuring only its cheaper half. The 19 to 26% cryptographic share is unchanged at the reported precision, since 1.52 s against 281.6 s is about half a percentage point. |

---

## 6. Open items this audit surfaced

Ordered by how much they would hurt if a reviewer found them first.

1. **No named-SOTA rung.** PLAYBOOK Stage 4 requires one; the ladder has
   five rungs and none is a competitor system. This is now the single
   largest evaluation gap, having overtaken the async-sealing gap that
   topped the previous compilation and has since been closed.
2. **Section 7's LoC and test counts are stale by roughly 3x** (I4, I5).
   Cheap to fix and exactly the kind of leftover constant reviewers notice.
3. **"Anchor append in the tens of milliseconds" is wrong** (D2). The
   measured figures are 301 ms, 658 ms, and 908 ms depending on the
   configuration. Rewrite the sentence, and reconcile the three before
   quoting one.
4. **RQ2's gap is no longer a missing rate; it is a missing recovery.**
   Corrected 2026-08-11 (finding R2-11): this item read "the only unmeasured term
   left is the object-store read rate", which `download_rate_gcp.json` closed on
   2026-07-31 at 172.6 MiB/s serial. Provisioning is 83 s (n=5). Every rate in the
   composition is measured, and the paper states the 19 to 26% share. What does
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
6. **FINDING-1** bounds what G3 may claim about a quorum and is unresolved
   by decision, not by oversight.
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
