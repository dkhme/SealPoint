# Reading notes: use the LONG RUN, not the six-step run

Two runs of the same configuration exist. **Cite
`fsdp_overhead_124m_longrun_gcp.json`. Do not cite the overhead percentages in
`fsdp_overhead_124m_gcp.json`.** This file explains why, because the two
disagree by a factor of forty on the headline and the reason is instructive.

| | six-step run | long run (2200 steps/arm) |
|---|---|---|
| baseline step | 54.36 ms | **54.83 ms** |
| contended step, SealPoint | 682.67 ms | **72.67 ms** |
| contention factor f, SealPoint | 12.56 | **1.33** |
| contention factor f, plaintext async | 1.49 | **1.07** |
| phase two, SealPoint | 24732 ms | **14960 ms** |
| contended steps sampled | 3 | **626** |
| commits skipped in flight | 1 | **0** |
| derived overhead at 300 s | 96.1% | **2.47%** |

## What went wrong in the six-step run

Not the baseline. The baseline agreed to within 1 percent, 54.36 against
54.83 ms, so the short sample measured the uncontended step correctly. An
earlier version of this file claimed otherwise, on the strength of wall-clock
arithmetic I got wrong by about forty minutes; that claim was withdrawn before
this run confirmed the baseline.

What was wrong was the **contended** step. That run used `--commit-every 3`,
giving a 163 ms commit interval against a 24.7 s commit, so a commit was always
in flight and the next was skipped. Its three "contended" samples were taken
while the training loop was competing with a 24-worker seal pool that never had
an idle moment, and one of the three steps took 1933 ms. Averaging three such
samples produced f = 12.56, which described a pathological cadence rather than
the system.

The long run spaces commits 1000 steps apart, samples 626 contended steps, and
skips nothing. **f = 1.33.**

The harness already refused to report the *measured* overhead for the six-step
run, because commits were being skipped, and that guard was correct. It did not
refuse the *contention factor*, and the derived curve is built from it, so the
withheld number was replaced by a derived number resting on the same broken
cadence. **That is the guard to add: refuse `contention_factor`, and everything
derived from it, when commits are skipped or the contended sample is thin.**

## What the long run supports

* **RQ1's target is met at the paper's interval.** SealPoint's derived overhead
  is **2.47% at a 300-second interval**, and the 3 percent crossover is at
  **247 s**. Measured directly at the run's own 54.8 s interval, with nothing
  withheld: **9.23%**.
* **The price of confidentiality and freshness is about one percentage point**
  at a 300-second interval: 2.47% against the plaintext asynchronous rung's
  1.46%. That subtraction is the number a practitioner asks for, and both sides
  of it move the same 1.819 GiB and persist off the training thread.
* **Per-commit costs**: stall 2553 ms, phase two 14960 ms, snapshot 1.819 GiB
  in 2 shards. The overhead numerator is 2553 + 14960 x 0.325 = 7415 ms, of
  which the stall is 34 percent and the phase-two contention 66 percent.
* Sealing does contend for CPU more than uploading does, 1.33 against 1.07, so
  the seal-worker sweep is still worth running. It is no longer the dominant
  term it appeared to be.

## What neither run supports

1. **The paper's state size.** 1.819 GiB per rank, not 21 GiB, because a larger
   state cannot seal at all until the 2 GiB AEAD chunking fix lands. Overhead
   scales with state size. **Do not carry 2.47% to the headline
   configuration**; it is a measured point on a smaller state, and it is
   evidence that the mechanism works, not that the target is met at 21 GiB.
2. **World size greater than one.** FSDP sharded nothing, so the per-rank state
   is the whole model, and there is no collective path, which on this platform
   is a mercy rather than a limitation.
3. **The negative stall delta.** SealPoint's stall is below the plaintext
   rung's in both runs, on the same state and the same `dcp.save`. Two commits
   per arm is too few to call it anything but variation. Do not report it.
