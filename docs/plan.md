# SealPoint — Section Plan and Resume State

States: `[ ]` not started, `[~]` in progress, `[x]` done.
Resume rule: find the first non-`[x]` item below, mark it `[~]`, draft it,
mark it `[x]`, then write a Resume Note before ending the session.

- [ ] `sections/00_abstract.tex` (deliberately last, per PLAYBOOK writing order)
- [x] `sections/01_introduction.tex` (Opus draft, Fable-reviewed: fixed correlated-evictions attribution, flagged sibling cross-cite TODO)
- [x] `sections/02_background.tex` (Opus draft, Fable-reviewed: 14 B/param derivation checked, CVM-plaintext inference verified correct)
- [x] `sections/03_threat_model.tex` (drafted by Fable; domain-separated adversary, G1-G4)
- [x] `sections/04_design_pipeline.tex` (Opus draft, Fable-reviewed: fixed a self-contradiction in the nondeterminism reasons — membership cannot vary within one epoch; fixed "host cores" terminology slip to "trust domain's vCPUs"; removed an unspecified GC claim; grammar fix in the GCM-SIV clause)
- [x] `sections/05_design_recovery.tex` (drafted by Fable: anchor realization, receipt-verified admission append, Algorithm 2, admission/key release, eviction handling)
- [x] `sections/06_security_analysis.tex` (drafted by Fable: per-goal attack/mechanism/failure-step arguments; G3 as a four-case analysis incl. split-view; residual leakage and the destruction bound named plainly)
- [x] `sections/07_implementation.tex` (drafted by Fable from the REAL
      artifact: LoC measured by wc, not estimated; dependency versions
      read from the installed environment; the two design gaps the
      artifact exposed reported as findings; the local ledger named as a
      test double and the CCF/Nimble bring-up named as the remaining
      integration step rather than described as done)
- [~] `sections/08_evaluation.tex` (methodology, baseline ladder, and RQ4
      COMPLETE with real measured results -- refusal is a protocol
      property, so it did not wait on the instances: 9/9 attacks refused,
      comparator accepted all 6 freshness attacks and loaded genuinely
      stale state in 3, refused all 3 integrity attacks (the fairness
      check), 0/20 false refusals. RQ1/2/3/5 carry [XX] pending the
      instance runs; the local sealing-throughput warning is recorded
      there as a flagged preliminary observation, explicitly NOT as this
      paper's RQ1 result.)
- [x] `sections/09_related_work.tex` (Opus draft, Fable-reviewed: verified the Gemini/Bamboo/Oobleck/Nimble system descriptions against the papers; split the counter-mechanism attribution per system — hardware-rooted for Memoir/Ariadne, enclave quorum for ROTE; pytorch-dcp bib entry added)
- [x] `sections/10_discussion_conclusion.tex` (drafted by Fable: anchor-outside-boundary limitation with the recursion residual, commit interval tau as a security parameter with the tau/2 expectation, three scope boundaries, conclusion without superlatives)

## Pre-writing status (carried over from ../TEE_Aligned_Confidential_FSDP_wip.md)

- [x] Thesis, threat model, component decomposition, strawman, and one true
      limitation are fixed (see `../TEE_Aligned_Confidential_FSDP_skeleton.txt`).
- [x] Platform migrated from Azure to Google Cloud and re-verified against
      primary sources (2026-07-28).
- [x] Two design bugs fixed: crash/re-execution nonce reuse (AES-256-GCM-SIV
      + per-incarnation HKDF keys) and freshness-anchor equivocation
      (pinned ledger identity + receipt-verified admission append).
- [x] Figures 1 (lifecycle architecture) and 2 (commit/recovery sequence)
      drawn as TikZ source with narrative captions, \input at point of use
      in sections 04 and 05; Figure 3 (cost plots) waits on measured data.
- [x] QA script `scripts/qa_check.py` (input targets, ref/label, cite/bib,
      placeholder counts) — passing with 0 hard failures.
- [x] Wiley `USG.cls` obtained and placed in `latex_style/`; **paper compiles**
      (first success 2026-07-28, MiKTeX/pdflatex). Fixed along the way: the
      `\step` macro name collision, the abstract command-vs-environment
      mismatch, the missing `\articledoi{}`, the missing header EPS images
      (placeholders where Ghostscript is unavailable), missing bib
      author/pages fields, and a `NJDnatbib.sty`/`wileyNJD-Chicago.bst`
      mismatched-mirror quirk (non-fatal, documented). Full details in
      `CLAUDE.md`'s Mechanics section and `docs/notes.md`. `Makefile`
      updated to tolerate the known nonzero-but-non-fatal exit codes.
- [ ] GPU quota requested (europe-west4-c, us-central1-a, us-east5-a).
- [ ] Self-hosted CCF/Nimble anchor bring-up on `n2d` SEV-SNP verified.

## Stage 4 artifact status

- [x] `sealpoint/` Python package: security core written by Fable
      (crypto.py: HKDF per-incarnation keys + AES-256-GCM-SIV sealing with
      coordinate-binding AAD; manifest.py: ciphertext digests, domain-
      separated Merkle tree, canonical manifest; anchor.py: interface +
      LocalFileAnchor test double with chained-head receipts; pipeline.py:
      Algorithm 1 phase two; recovery.py: Algorithm 2 refusal predicate).
- [x] Smoke test (sealpoint/tests/smoke_test.py) passing 7/7: honest
      roundtrip, rollback refused, cross-commit substitution refused,
      modified ciphertext refused, missing shard refused, cloned-ledger
      receipt refused, per-incarnation key separation.
- [x] SPEC GAP found by implementing and fixed in both code and paper:
      the commit record (H(M), t, e) does not carry the sealing
      incarnation, so recovery had no authenticated source for the
      UNSEALING key. Manifest now records seal_incarnation (bound via the
      anchored H(M)); sections 04 (manifest field list) and 05 (Algorithm
      2 derives K_seal from the verified manifest's coordinates, prose on
      the two key lineages) updated; paper recompiles clean.
- [x] storage.py: DCP integration, written as a WRAPPER around DCP's own
      FileSystemWriter/Reader rather than a custom StorageWriter subclass
      (rationale in the module docstring: keeps SealPoint's cryptography
      out of DCP's chunking/threading internals, and preserves the paper's
      two-phase discipline). Plaintext staging is an in-TD tmpfs path;
      shard_index is the position in a SORTED file listing, so the
      nonce input is deterministic across processes and platforms.
- [x] DCP integration test (sealpoint/tests/dcp_roundtrip_test.py) passing
      5/5 with real torch 2.13.0+cpu: DCP save->seal->anchor, DCP load
      returning bit-identical tensors, a second commit in the recovered
      incarnation, ROLLBACK REFUSED end-to-end through the DCP path, and
      no plaintext left in staging afterwards.
- [x] RQ1 commit-cost benchmark (sealpoint/bench/commit_cost.py) with full
      run provenance and explicit caveats naming what it does NOT measure.
      **It already contradicts two projections -- see docs/notes.md
      "First measured findings".**
- [x] Full pytest suite (sealpoint/tests/test_core.py): 96 tests, all
      passing, no xfail. One class per paper claim; includes exhaustive
      single-bit-flip over a whole ciphertext, hand-written Merkle
      known-answers, CVE-2012-2459 promotion-vs-duplication, and the G3
      four-case analysis with one method per case.
- [x] Adversarial harness (sealpoint/adversarial/harness.py): 9/9 gated
      attacks refused, 0 known gaps, 0/20 false refusals on honest
      recoveries. Includes a FAIR freshness-free baseline that performs
      the same integrity checks and differs only in having no anchor --
      it correctly refuses all 3 integrity attacks and accepts all 5
      freshness attacks, which is what isolates the price of G3.
      Writes results_raw/adversarial_results.json for the RQ4 table.
- [x] **The harness found and we fixed a third design bug** (replayable
      admission receipt = rollback with no forgery, plus incarnation-key
      reuse). Root cause was an under-specified protocol, not only code;
      Sections 5 and 6 updated alongside anchor.py/recovery.py. Full
      write-up in docs/notes.md, "Design bug #3".
- [x] GCS ObjectStore client (sealpoint/gcs_store.py, Opus) with a fake-
      client test suite: put/get roundtrip, KeyError on a missing blob,
      NotFound translated rather than propagated, and -- beyond the brief
      -- a transport failure raising StoreOperationalError rather than
      KeyError, so network flakiness can never inflate RQ4's refusal
      count. An AST check pins the lazy-import guarantee so it cannot rot.
- [x] Cloud benchmark (sealpoint/bench/cloud_commit.py, Opus): per-stage
      RQ1 timings with 95% CIs, an RQ5 evacuation-completeness mode, GPU
      and GCP-metadata provenance with clean fallbacks, and a caveats
      list that fires for everything unavailable in a given run.
- [x] **Parallel sealing pool (sealpoint/sealpool.py, Fable)** -- see the
      threading finding below. Persistent worker processes over shared
      memory; sealpool_test.py asserts pool-sealed ciphertext is
      byte-identical to serial, because a parallel sealing bug would not
      surface until recovery months later.
- [~] Real anchor client (sealpoint/ccf_anchor.py, Fable): CLIENT written
      against the documented CCF API (GET /app/tx, GET /app/receipt) and
      tested 16/16 against a fake TRANSPORT, so every protocol branch
      executes. Three things a naive client gets wrong are pinned by
      tests: a returned write is not a commit (poll to Committed);
      `Invalid` is definitive and aborts rather than retrying; a 202 with
      Retry-After on the receipt query is honoured. Operational failure
      (AnchorUnavailable) is kept distinct from an untrustworthy answer
      (AnchorRejected) so an unreachable anchor can never be counted
      among RQ4's refusals.
      STILL OPEN, and marked in the module: (a) full receipt verification
      -- walking the Merkle proof to the root, checking the node
      signature, and chaining the node cert to the PINNED service
      identity -- is not implemented and currently only fails closed on
      structural checks; no security claim may rest on this client until
      it is. (b) The CCF application itself (TypeScript/C++) exposing
      POST/GET /app/sealpoint/records is unwritten; ccf_anchor.py's
      docstring specifies exactly the contract it must satisfy.
      (c) Never run against a live service.

## Resume Note

**2026-07-28 (session 3, first successful compile).** Took the paper from
"never compiled" to a real, readable 11-page PDF. This was pure Fable work
(debugging a real toolchain needs the actual class file read line by line,
not delegatable to a spec-following agent). Found and fixed, in order:
(1) `\step` colliding with an already-defined control sequence somewhere in
the tikz/pgfplots chain — renamed to `\tstep` project-wide; (2) `USG.cls`
loads `algorithm+algorithmicx+algpseudocode` itself, so `algorithm2e`
(loaded in `paper.tex`) conflicts — removed it and rewrote both Algorithm
floats in `algorithmic`/`algpseudocode` syntax; (3) a wrong
`\bibliographystyle{USG}` line (no such file; the class sets one
automatically from the `ASNA` option) — removed; (4) `\abstract` is a
class-redefined two-argument *command*, not an environment, and must run
*before* `\maketitle` — restructured `00_abstract.tex` and `paper.tex`
accordingly; (5) the header unconditionally needs `\thearticledoi`, only
defined by calling `\articledoi{}` — added (empty, pre-DOI); (6) the header
unconditionally needs `Wiley_logo.eps`/`allergy.eps` — downloaded into
`images/`, with placeholder converted-PDFs since this machine has no
Ghostscript; (7) several bib entries had no `author` (rendering `??`) or no
`pages` (triggering a `wileyNJD-Chicago.bst` stack bug) — fixed with real,
verified data (DBLP/USENIX/VLDB), never fabricated; (8) discovered
`NJDnatbib.sty` (fetched from a second, different unofficial mirror since
the primary one didn't ship it) and `wileyNJD-Chicago.bst` are not a tested
matched pair — they have a confirmed, non-fatal, alternating-pass quirk,
fully documented in `docs/notes.md`, that does not block reading the PDF.
Next session: 07 (implementation) and 08 (evaluation) still wait on the
real artifact/GPU quota; the abstract is the true last thing to write.
Consider getting real Ghostscript installed (user's call, not done
unilaterally) to replace the two placeholder header images before any
real submission.

**2026-07-28 (session 2).** Design sections done. Fable wrote
`05_design_recovery.tex` directly (anchor realization, the two equivocation
bindings, receipt-verified admission append as the source of the incarnation
number, Algorithm 2, admission/key release via GCA→WIP→KMS, eviction
handling); an Opus agent drafted `04_design_pipeline.tex` under a tight spec
(Algorithm 1 plus the load-bearing nonce-reuse argument). Fable review of 04
caught and fixed: a self-contradiction (listing membership variation as a
nondeterminism source inside a same-epoch argument), a "host cores"
terminology slip (host = adversary domain; corrected to trust domain's
vCPUs), an unspecified background-GC claim, and one broken sentence.
Cross-checks 04↔05 verified (ι provenance, fail-closed commit retry).
Sections 01-05 all drafted. Next session: 06 security analysis (Fable —
argues G1-G4 against the drafted design), then 09 related work (Opus,
taxonomy from wip §2), then 10 discussion (Fable). 07/08 wait on the
artifact and results. Wiley `USG.cls` still missing — no compile yet.

**2026-07-28 (session 1, Stage 3 start).** Division of labour: Fable wrote
`03_threat_model.tex` directly; two Opus agents drafted `01_introduction.tex`
and `02_background.tex`. Fable review fixed the correlated-evictions
attribution and verified the 14 B/param derivation and the CVM-plaintext
inference. Labels added to all stubs.
