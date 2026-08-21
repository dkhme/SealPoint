# SealPoint — Invariants

Non-negotiable technical facts and forbidden phrasings. Automated rewrite
passes must never erode these. Referenced from `CLAUDE.md`.

## Venue class constraints (discovered 2026-07-28, from reading USG.cls itself)
- `USG.cls` (ASNA option) loads `algorithm+algorithmicx+algpseudocode` itself
  and owns the `algorithm` float environment. Never `\usepackage{algorithm2e}`
  — it redefines the same environment and conflicts. All algorithm floats use
  `algorithmic`/`algpseudocode` syntax (`\State`, `\For..\EndFor`, `\If..\EndIf`,
  `\Call{}{}`, `\Require`/`\Ensure`).
- The class sets `\bibliographystyle` automatically from the `ASNA` option
  (resolves to `wileyNJD-Chicago.bst`, numbered style). `paper.tex` must not
  declare its own `\bibliographystyle` — there is no `USG.bst`.
- `latex_style/` holds `USG.cls` and `wileyNJD-Chicago.bst`, sourced from the
  Wiley Author Services mirror at github.com/cameronbracken/WileyDesign
  (v6.0, 2024-05-07). Re-verify against Wiley's own CCPE author page before
  final submission in case the class has been updated since.

## Compile-environment placeholders (NOT for submission)
- `images/Wiley_logo-eps-converted-to.pdf` and
  `images/allergy-eps-converted-to.pdf` are minimal blank placeholder PDFs,
  generated 2026-07-28 because this machine has no Ghostscript and pdflatex
  cannot rasterize the real `Wiley_logo.eps`/`allergy.eps` header graphics
  USG.cls's `\@maketitle` unconditionally includes. These are purely
  cosmetic publisher branding that Wiley's own typesetting replaces at
  acceptance; the placeholders only unblock local draft compilation.
  **Before final submission**: install Ghostscript and delete these two
  placeholder files so `epstopdf` regenerates the real renders, or confirm
  with a real Overleaf/Wiley compile that the actual logos are not required
  in the submitted manuscript PDF.

## Known upstream bug: NJDnatbib/wileyNJD-Chicago parity warning (non-fatal)
Confirmed 2026-07-28 by direct testing: repeated `pdflatex` passes after
`bibtex` **strictly alternate** between a clean exit and a
`! Missing = inserted for \ifnum` error at the first multi-citation in the
Introduction — odd-numbered passes are clean, even-numbered passes hit the
error, and no number of additional passes ever converges to a stable,
warning-free state. Under plain `-interaction=nonstopmode` (no
`-halt-on-error`) this is **not fatal**: pdflatex auto-inserts the missing
token and keeps going, producing a complete, correctly paginated
`paper.pdf` on every single pass regardless of which alternation it hits —
confirmed by checking the log tail of an "error" pass and finding
`Output written on paper.pdf (11 pages, ...)` all the same. It only becomes
a hard, no-PDF failure under `-halt-on-error` (a debugging flag, not part
of the normal `Makefile` recipe). The nonzero exit code on affected passes
is why every step in the `Makefile` recipe is prefixed `-`.

Best-understanding root cause, from reading `NJDnatbib.sty` (lines
~794-797, a `\ifnum\the\catcode`#N=11` check used to detect whether a
citation's year already carries a `natexlab` disambiguation letter): once
bibtex assigns `a`/`b`/`c`/`d`/`e` suffixes to distinguish same-author-
same-year entries (we have five `gcp-*` entries, all authored
`{Google Cloud}`, all dated 2026), a second exposure to an already-suffixed
year during a later pass hits a comparison this version of `NJDnatbib.sty`
mishandles. This is very likely a **version mismatch between two different
unofficial mirrors**: `NJDnatbib.sty` came from github.com/schnorr/wileyorg,
`wileyNJD-Chicago.bst` from github.com/cameronbracken/WileyDesign — the two
were never a tested, matched pair, unlike files obtained together from a
single official Wiley/Overleaf source.

**Practical effect for drafting**: none that blocks reading the paper — a
correct PDF comes out of every build. The residual is cosmetic: citation
numbers and cross-references may be stale by one pass count on whichever
alternation the last `pdflatex` call landed on, so double-check numbering
before treating a specific in-text citation number as final.

**Before final submission**: obtain the LaTeX kit directly from Wiley's own
author portal or the CCPE-specific Overleaf template (not a third-party
mirror), which should ship a matched `NJDnatbib.sty`/`.bst` pair without
this quirk, or reduce the `gcp-*` entries to fewer than two sharing
identical (author, year) so bibtex never needs to invent a disambiguation
letter.

## Known upstream bug: wileyNJD-Chicago.bst stack underflow
The WileyDesign mirror's own README documents this: "The original template
has bugs in wileyNJD-Chicago.bst that cause BibTeX errors." Confirmed
2026-07-28: several `@inproceedings`/`@article` entries trigger "You can't
pop an empty literal stack" around line 1737 of the bst, correlated with a
missing `pages` field. Fixed by adding real, DBLP/USENIX/VLDB-verified page
ranges to `mohan2021checkfreq` (203-216), `thorpe2023bamboo` (497-513),
`angel2023nimble` (193-208), and `howard2023ccf` (225-240); `strackx2016ariadne`
already had 875-892. Entries where I could not confirm a real page range
(`wang2023gemini`, `jang2023oobleck`, `athlur2022varuna`, `parno2011memoir`,
`matetic2017rote`) still trigger the warning; this is the known upstream bst
bug, not a fabricated-vs-real-data issue on our side, and is left as a
cosmetic BibTeX warning rather than papered over with invented page numbers.
Re-verify page ranges for these five against DBLP before final submission,
which should also silence the warning once real data is available.

## RQ3 findings (2026-07-28) — a paper claim was wrong by 5x

Source: `python -m sealpoint.bench.manifest_scaling --reps 5`,
`results_raw/manifest_scaling.json`.

**The "32 bytes per shard" claim in Section 4 was wrong.** Measured
140-162 bytes per shard depending on the object-key scheme (I verified
140.55 independently with a short key; the benchmark measures 161.87 with
the production key format). Cause, visible in one serialized entry: the
digest is 32 bytes but the canonical JSON carries it as **hex, 64
bytes**, plus the object key, the index, the length, and the JSON keys
and punctuation. The sentence was true of the digest and false of the
manifest. Corrected in Section 4 to state both. This number is fully
deterministic and reproduces byte-for-byte across runs, unlike the
timings.

**The dominance claim survives but the margin was overstated.** Section 8
had quoted a single 64 MiB / 8-shard point (digests 16.2 ms vs Merkle
root 0.01 ms), which reads as three orders of magnitude. Across the
$10^2$-$10^4$ sweep the ratio against the *bare Merkle root* is 5.9-7.3x,
but against the *whole* manifest term (build + serialize + H(M) + parse +
root check) it is only 1.1-1.7x — because JSON serialization, not the
tree, is what a manifest costs. Dominance is a function of shard SIZE,
not shard count. Section 8 rewritten to say so.

**Two terms Section 8 treated as additive are nested.**
`Manifest.digest()` calls `canonical_bytes()`, which calls `root_hex()`,
so "Merkle root" is contained inside "manifest build + H(M)". Adding
them double-counts.

**Granularity (4d) crossover.** At constant payload, going 100x finer
(10^2 -> 10^4 shards) grows the manifest 100x and roughly doubles both
commit- and recovery-side manifest work; the manifest goes from ~1% of
commit-side cost to ~45%. That is the real price of per-tensor
granularity.

**Stability discipline.** Sizes reproduce exactly; timings move ~±10%
run to run, and the N=100 `dig/merkle` ratio ranged 4.09-5.96x across
five runs because its denominator is a 0.07 ms stage dominated by
scheduler noise. Ratios built on the smallest stage are not quotable;
the verdicts are stable even where the values are not.

## Ablation findings, local CPU (2026-07-28) — 4c and 4e

Source: `python -m sealpoint.bench.ablations --reps 5`,
`results_raw/ablations.json`. Local CPU, local store, test-double
anchor — none of it is an instance result.

**4c, sync vs async, measures STALL and not total work.** Timing the two
commits end to end would show asynchrony as no faster, because it does
the same work; what it buys is training-thread stall. Measured on a
64 MiB commit: stall falls from ~200 ms to ~20 ms, about 10x, while
total wall-clock is unchanged. The benchmark reports the unchanged total
too, so a reader can see asynchrony *moves* cost rather than removing
it.

**4e, anchor batching, is a bad trade against a cheap anchor.** Batching
4 commits per anchor append saves only ~6-7% of commit time while
multiplying the destruction bound tau by 4 — an eviction then loses up
to four commits instead of one. That supports keeping the append on the
commit path, which is the design's choice. IMPORTANT: the saving scales
with anchor latency, and this was measured against a local file. A real
CCF service over the network makes each append far more expensive, so
this trade must be re-judged on the instance, not settled here.

**A measurement bug caught in my own benchmark, worth recording as a
method note.** The first version of 4e ran ONE commit in the on-path arm
and `k` commits in the batched arm, then reported the batched arm as
~4x slower. That number measured nothing but the workload difference.
Both arms now perform exactly `k` commits and differ only in the number
of anchor appends. Any ablation that changes two things at once produces
a number that looks like a result and is not one.

**Ladder rung 1 now exists as a number.** Plaintext DCP save of a 64 MiB
state: ~90 ms, no sealing, no manifest, no anchor. The floor the paper
compares against had been exercised but never timed.

## Gap #4, found by the claim-evidence matrix: async sealing was UNBUILT (FIXED)

Found 2026-07-28 while building `docs/claim_evidence.md`, which exists
precisely to surface this class of problem. The abstract promises
"asynchronous sealing to hold checkpoint overhead below 3 percent", the
contribution bullet promises "asynchronous overlap with training",
Figure 2 labels phase one "training stalls **only here**", and the
ablation ladder lists sync-versus-async as a rung. **None of it was
implemented.** `storage.save_sealed` ran phase one and phase two back to
back on the caller's thread, so the training loop stalled for the whole
commit and there was nothing to ablate.

This is a worse category than an unmeasured claim: it is an unbuilt
mechanism underpinning the paper's headline number. A reviewer running
the artifact would have found the central overhead claim unreproducible
by construction.

Fixed by `sealpoint/async_commit.py`: a `CommitScheduler` that hands the
snapshot to a background worker and returns, plus `Snapshot` and
`AsyncCommitHandle`. Three design points that the obvious implementation
gets wrong, each pinned by a test in `async_commit_test.py`:
  * **One commit in flight, enforced.** Two unanchored manifests in the
    air for one job would let the ledger order commits by thread race
    rather than step number. A second submit raises `CommitInFlight` and
    the caller chooses to wait or skip.
  * **Failures re-raise at `wait()`**, never a silent skip: a commit
    that failed to anchor did not happen, and a loop that never learns
    this believes it has durability it does not.
  * **Orchestrator is a thread, not a process**, and this does not
    contradict the sealpool finding: the AEAD work is in the process
    pool; this thread only waits on the pool, the store, and the anchor,
    all of which release the GIL.

The central test measures that `submit()` returns *while the commit is
still running* (against a deliberately slow anchor), because a test that
only checked "the commit eventually lands" would pass on the synchronous
implementation this replaced.

## Design bug #3, found by the artifact: replayable admission receipt (FIXED)

Found 2026-07-28 by the adversarial harness while writing RQ4, confirmed
by two strict-xfail tests, then fixed in code and paper. This is the third
security bug the SealPoint design has shed, and the second one the
*artifact* caught that review of the prose did not.

**The hole.** `recovery.recover()` verified the admission receipt against
the pinned service identity and then checked only that the receipt-proven
prefix ended in *some* admission record for the right job — never that it
was the record the group had just submitted. A network adversary (in
scope, Section 3) could therefore replay the genuine, correctly signed
receipt of an *earlier* admission append. Everything verified: the
signature was real, the ledger honest and append-only, the prefix ended in
an admission for the right job, and the epoch check passed because that
record's epoch was still the successor of everything before it. The group
resumed from whatever commit was latest at that earlier moment — **a full
rollback with no forgery anywhere**, precisely what G3 forbids.

**Second consequence.** The incarnation number is taken from the receipt's
index, so the replayed group re-derived a sealing key an earlier
incarnation had already used at the same (step, shard) coordinates —
reopening the (key, nonce) reuse channel Section 4 claims to close by
construction. One replay thus broke G3 *and* G1.

**Why prose review missed it, and why it was a PAPER bug not just a code
bug.** Section 6 case (ii) argued "the receipt is bound to the group's own
fresh append, which no recorded stale view contains". That sentence reads
as airtight, but the protocol never made the binding *checkable*: with an
unchanged membership, two admission records are byte-identical, so even an
exact record-equality check could not tell the replayed record from the
fresh one. The claim assumed a property the specification did not provide.

**The fix.** `AdmissionRecord` carries a fresh 256-bit per-recovery
challenge, and recovery requires the proven prefix to end in *exactly* the
record it submitted, challenge included. Only the true append of that
record can produce such a prefix. Updated together: `anchor.py`,
`recovery.py`, Section 5 prose and Algorithm 2 (challenge line + own-record
refusal line), and Section 6 case (ii) — which now states *why* the case
holds instead of asserting that it does.

**Guards.** Two regression tests in
`test_core.py::TestG3FourCaseAnalysis` (replay refused; replay cannot
reissue a used incarnation key), and the harness scenario promoted from
`KNOWN_GAP_SCENARIOS` to `GATED_SCENARIOS`, so a regression breaks the
build rather than quietly weakening the claim.

## First measured findings (local CPU, 2026-07-28) — two projections at risk

Source: `python -m sealpoint.bench.commit_cost --mb 64 --shards 8 --reps 5`,
raw JSON in `results_raw/commit_cost.json`. These are **local
single-threaded Python-on-Windows numbers, not the a3-highgpu-1g
measurements the paper will report** — but they already contradict two
numbers currently written as projections, so record them now rather than
be surprised on the real instance.

1. **The GCM-SIV/GCM ratio is 3.84x, not "roughly twice".** The skeleton's
   Section 4.2 derivation says GCM-SIV costs "up to roughly twice" bare
   GCM. Measured: SIV 125.9 ms vs GCM 32.8 ms for the same 64 MiB
   (508 MiB/s vs 1953 MiB/s). Plausible causes: GCM-SIV really is
   two-pass, and OpenSSL's bare-GCM path is far more aggressively
   optimized (AES-NI + CLMUL) than its newer GCM-SIV path. Re-measure on
   the SKU before the "price of misuse resistance" ablation number goes
   into the paper; if the real hardware agrees, revise the projection
   rather than the measurement.

2. **The 2-4 s sealing projection for 21 GB is reachable, but ONLY with
   worker processes over shared memory — a thread pool delivers exactly
   nothing.** This finding went through two corrections; the final
   version is measured three ways
   (`scripts/probe_seal_parallelism.py`, 64 MiB in 16 shards, 16 logical
   CPUs):

   | strategy | rate | speedup |
   |---|---|---|
   | 1 thread (floor) | 493 MiB/s | 1.00x |
   | 8 threads | 484 MiB/s | **0.98x** |
   | 8 processes, cold pool | 359 MiB/s | 0.73x |
   | 8 processes, warm pool + shared memory | **2497 MiB/s** | **5.07x** |
   | *control:* sha256, 8 threads | — | 4.52x |

   The threads result is not a machine limitation: the SHA-256 control
   over the identical shards scales 4.52x on the same pool, proving both
   the pool and the machine have headroom. `cryptography` 49.0.0 uses a
   Rust/pyo3 backend that **holds the GIL across `AESGCMSIV.encrypt`**
   (the older CFFI binding released it), so threaded sealing serializes.

   The cold-pool figure is a trap worth naming: process startup on
   Windows (spawn, re-import per worker) dominates a 64 MiB payload and
   makes processes look *worse* than threads. Warming the pool — which is
   what a real job does, creating it once and committing every few
   minutes for days — is what reveals the 5.07x.

   Consequence for the design: phase-two sealing must use a **persistent
   worker-process pool reading shards out of shared memory** (so the
   21 GB is never pickled across the process boundary), not the
   `ThreadPoolExecutor` that looks natural. RQ1 must report the achieved
   scaling factor and must state which parallelization strategy produced
   it.

   *Derived, not measured:* at the 8-process warm rate, 21 GB takes
   ~8.6 s; if per-core rate and scaling hold to the instance's 26 vCPUs
   it lands near ~2.7 s, inside the projection. Both numbers are
   extrapolations from a laptop and neither belongs in the paper as a
   result — the SKU decides.

Cheap terms confirmed cheap, as the paper assumes: SHA-256 shard digests
run at ~3955 MiB/s, and the Merkle root (0.01 ms) and manifest build plus
H(M) (0.03 ms) are negligible beside sealing — consistent with the
paper's "the shard-content digests, not the tree, dominate".

## Reserved notation
- $\seal{K}$ — AEAD sealing under key $K$ (always AES-256-GCM-SIV in prose).
- $h_i$ — shard digest; $r$ — Merkle root; $M$ — manifest.
- $n$ — anchored ledger counter/index.
- $e$ — membership epoch; $t$ — training step; $\iota$ — incarnation number.

## Primitive choices (fixed; do not substitute without a design review)
- Sealing: **AES-256-GCM-SIV**, not bare GCM. Nonce bound to (step, shard);
  key derived via HKDF from (job data-encryption key, incarnation number).
  Reason: a long-lived key with deterministic nonces lets a crash between
  upload and anchoring force nonce reuse under adversary-controlled eviction
  timing — see `docs/skeleton.txt` Section 3.3 for the full argument.
- Freshness anchor: self-hosted, owner-governed CCF or Nimble on three
  `n2d` AMD SEV-SNP CVMs. Not a managed service — Google Cloud publishes
  none. Recovery uses a **receipt-verified admission append**, never a bare
  ledger head read (a bare head read is replayable by a network adversary).
- Ledger service identity + governance digest are **pinned in the attested
  worker image** and required by the Cloud KMS allow policy — this is what
  closes the cloned-ledger equivocation attack.
- Attestation: Google Cloud Attestation (Intel TDX quote + NVIDIA GPU
  attestation result via nvtrust/NRAS) → Workload Identity Pool → Cloud KMS
  allow policy. Never write as if a bare TDX quote implies freshness — it
  attests identity, not progress.

## Anchor-rollback demonstrated in the harness (the §7 ask, closed)

The supervisor asked for "a demonstrated anchor-rollback detection", not
an assurance. The harness now has it. One operator action in all three
scenarios -- restore an anchor's disk image, i.e. truncate its ledger
file on disk -- with one variable: how many anchors were reverted and
whether a quorum exists to compare them.

| scenario | scope | outcome |
|---|---|---|
| `anchor_rollback_single_member` (1 of 3 reverted) | **gated** | **DETECTED** |
| `single_anchor_rollback_baseline` (1 anchor, no quorum) | comparator | undetected |
| `anchor_rollback_all_members` (all 3 reverted) | stated residual | undetected |

Measured detail from the gated run: the reverted node reported
`step=200` while its two peers reported `step=301`, and the disagreement
raised `AnchorDivergence`. Gated count went 9 -> 10, still 100%, false
refusals still 0/20.

**The contrast is the result.** Same revert, single anchor: passed
unnoticed. That is what isolates what k-of-n buys, exactly as the
freshness-free baseline isolates what the anchor buys.

Three schema rules keep this honest, and they matter more than the rows:

1. **Only `scope == "gated"` enters the refusal rate and the exit
   status.** The residual and the comparator live in a separate JSON key
   (`anchor_rollback_ungated`) so no reader can sum them into a rate.
2. **A new failure mode: `outcomes_match_documentation`.** Every
   scenario declares `expected_outcome`, and the run **fails with exit 3**
   if any outcome disagrees. A residual that unexpectedly starts
   detecting is a documentation defect, not a win -- without this the
   temptation would be to quietly reclassify it as a success.
3. **Availability is never a detection.** `QuorumUnavailable` lands in
   `operational_error`; only `AnchorDivergence` sets a detection.

`independent_domains` travels on every record. The scenarios use 3
domains (§10's strongest rung); our testbed has **1** (three zones, one
provider), so for the deployment we actually measured the all-members
residual is not hypothetical. §8 says this in the text rather than
letting a reader infer otherwise.

## Supervisor §7 answered: G3's circularity, and why the design is not circular

The supervisor's §7 was the hardest critique in the review and, as the
paper then stood, it landed: SealPoint defends against an operator with
root on every host, then anchors freshness in three CVMs hosted by that
operator. Reducing the rollback target from a gigabyte checkpoint to a
kilobyte ledger looks like no gain — a small ledger on a counter-less
TDX CVM is arguably *easier* to revert. And a recovering worker cannot
resolve it from inside: after eviction it holds nothing but its measured
image, so pinning the anchor identity proves *which* service answered,
never that its state is current.

**Two things break the symmetry, and only one of them was in the paper.**

1. *Consistency across members.* `sealpoint/witness.py` adds
   `QuorumAnchor`: k-of-n, and it **refuses on disagreement rather than
   taking the majority**. Voting would tolerate precisely the compromise
   G3 exists to catch. Reverting one member now yields a detection.
   `witness_test.py` demonstrates it by physically truncating one
   member's ledger file, which is what a root operator restoring a disk
   image actually does.

2. *The argument the size reduction was really making, which the paper
   had never stated.* A gigabyte of sealed state **must** stay in the
   operator's domain — nobody mirrors it elsewhere every commit. A
   kilobyte of digests carries **no confidentiality**, so it can be
   replicated to a second provider, another trust domain, or a public
   transparency log for almost nothing. The reduction is not a claim
   that small things are harder to roll back; it is what converts an
   object that *must* live with the adversary into one that need not.

**The escape ladder**, now in the Discussion, with the rung our own
evaluation stands on named honestly:

| Rung | Survives | Our testbed |
|---|---|---|
| same-provider, multi-zone | accident, partition | ← **this one** |
| second-provider member | a single-operator adversary | not evaluated |
| public transparency log | every provider | not evaluated |

`QuorumAnchor.independent_domains` reports the count so no reader can
assume more independence than a deployment bought: three zones of one
provider is **one domain**, and the class says so in `describe()`.

**What is still true and now stated rather than buried:** an adversary
who consistently reverts *every* member wins silently. G3 is therefore
conditional — it holds while one member lies outside the adversary's
reach — and Section 3 states the condition in the goal itself rather
than deferring it to a limitations paragraph.

## Prerequisite #2 closed: async overlap is now wired into cloud_commit

Done 2026-07-29, in response to the supervisor prescreen §2.2 ("the
single most important change, for it is what makes the paid measurement
non-trivial").

**The problem the supervisor identified was real and subtle.** Reporting
steady-state overhead as *stall over commit interval* satisfies the "<3
percent" claim trivially: lengthen the interval and any stall becomes a
small fraction of it. That measures the interval, not the system.

`stage_async_overlap` in `bench/cloud_commit.py` measures the honest
quantity instead: **training throughput with and without concurrent
async commits**, using the real `CommitScheduler` and `SealPool`. Phase
two competes for CPU, memory bandwidth and NIC; on the instance the
phase-one snapshot also competes for the GPU copy engines. The
difference in training time IS the overhead.

**First local result is alarming and worth carrying into the run:**
on CPU with a 32 MiB payload and a commit every 4 steps, training slowed
by **+481%**, and **4 of 6 commit attempts were skipped** because the
previous commit had not finished. Two caveats the tool emits itself:
(a) a CPU matmul proxy contends with the sealing pool far more directly
than a GPU-bound trainer would, so this is a pessimistic bound, not the
platform result; (b) when commits are skipped the reported overhead
*understates* the cost of the requested cadence.

What this predicts for the instance: because training there is
GPU-bound and sealing is CPU-bound, contention should be far lower —
but "far lower than +481%" is not obviously "below 3%", and the claim
now depends on a measurement rather than on an arithmetic choice. That
is exactly the point of making the paid run non-trivial.

## WITHDRAWN CLAIM: RQ2's "freshness verification under 10 percent of recovery"

Withdrawn 2026-07-29. The skeleton's projected abstract promises
"freshness verification to add under 10 percent to a recovery dominated
by VM provisioning". **Do not reinstate this when the abstract is
written.** Full derivation in `docs/rq2_analysis.md`; the short version:

- Two numerator terms (attestation/KMS, live anchor) cannot be measured
  from this artifact at all — neither path is built.
- The derivable part is unfavourable as the code stands: serial
  unsealing of a 21 GB rank at the measured 494.9 MiB/s is ~40 s, and
  `recovery.py` hashes every shard twice (lines 141 and 145), so
  verification alone is ~50 s. For that to be under a tenth of
  recovery, provisioning plus re-shard would have to exceed ~474 s.
- Pooling the unseal (the remedy `sealpool.py` already applies to
  sealing but was never extended to recovery) and reusing the first
  hash brings verification to ~9 s, at which point the threshold falls
  to ~100 s of provisioning — plausible, but unmeasured.

What may be claimed instead is the **bound**: cryptographic recovery
cost is state size over the measured AEAD and hash rates, it is
parallelisable, and the ratio turns on a provisioning time that belongs
to the platform, not to SealPoint. Section 8's RQ2 subsection is written
this way already.

## Forbidden phrasings
- Never write "encryption ensures freshness" or any equivalent — AES-GCM
  (or GCM-SIV) authenticates contents, never recency.
- Never call the anchor a "managed" service — it is self-hosted by design,
  because none exists on Google Cloud.
- Never attribute an Azure-only capability (Scheduled Events, Key Vault SKR,
  Azure Confidential Ledger, VMGS-backed vTPM persistence) to this
  deployment. This platform is Google Cloud throughout.
- Never present a flex-start (non-preemptible once running) measurement as
  a Spot (preemptible) measurement, or vice versa. Label every number with
  its provisioning model.
- Never present a projected/derived number without its one-line derivation
  and an explicit "expected" label, and never let a projection survive past
  the point where a real measurement exists for the same quantity.

## Platform facts to re-verify before submission and camera-ready
(dated 2026-07-28 — Google Cloud is a fast-moving product surface)
- `a3-highgpu-1g`: Intel TDX, 1x H100 80GB SXM, 26 vCPU, 234GB, 25 Gbps,
  Spot/flex-start only, zones {europe-west4-c, us-central1-a, us-east5-a}.
- Spot preemption: metadata `instance/preempted`, ACPI G2, 30s default /
  120s preview (`--preemption-notice-duration`).
- flex-start: max 7-day run duration, non-preemptible once RUNNING.
- No managed confidential-ledger service on Google Cloud (as of 2026-07).
- CCF and Nimble both document Azure-tested SEV-SNP deployment paths only;
  Google Cloud SEV-SNP bring-up (VCEK chain, endorsements) is unverified —
  this is the project's top technical risk (see `docs/wip_notes.md` §7).
