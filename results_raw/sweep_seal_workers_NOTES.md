# Seal-worker sweep: RETRACTED 2026-07-31, it measured the shard count

**RETRACTION, added 2026-07-31. The conclusion below, that the pool saturates at
or below 8 workers, does not follow from this data and should not be cited.**

`SealPool.seal_all` submits one task per shard. The `124m` preset produces a
1.819 GiB snapshot in **2 shards**, so at most 2 workers can ever be busy,
whatever `--seal-workers` is set to. w24, w8, and w4 therefore all reduce to the
same two-worker sealing, which is exactly why they measure the same. The sweep
varied a number that could not take effect.

What the two points below do still establish is narrower and still useful: the
default of 24 workers costs nothing on a 2-shard commit, so the worry that a
large pool starves the training loop is unsupported. The claim that the pool
saturates by 8 workers is withdrawn.

Worth rerunning at `1.5b`, which after the chunking fix produces 19 shards and
can therefore actually use a pool. See
`docs/decisions/RUN-PLAN-CHUNKED-LARGE-STATE.md`.

---

# Original notes: two valid points, and a design flaw below them

Run 2026-07-31 on `sealpoint-w0`, `124m` preset, 1.819 GiB snapshot in 2 shards,
world size 1, live CCF anchor, real bucket, 900 steps per arm,
`--commit-every 400`, arms `train_only,sealpoint_async`.

## Valid points

| seal workers | baseline step | contended step | f | stall | phase two | skipped | derived at 300 s |
|---|---|---|---|---|---|---|---|
| 24 | 54.91 ms | 70.03 ms | 1.275 | 2968 ms | 21.91 s | 0 | 3.00% |
| 8 | 54.82 ms | 69.37 ms | 1.265 | 2985 ms | 21.61 s | 0 | 2.91% |

**Finding: between 8 and 24 workers nothing changes.** The contention factor
differs by 0.01 and phase two by 1.4 percent, both inside run-to-run variation.
The pool saturates at or below 8 workers on this instance, so the default of
`cpu_count - 2`, which is 24 here, buys nothing. It also costs nothing, which is
the more useful half of the answer: the earlier suspicion that a 24-worker pool
was starving the training loop does not survive a sample large enough to test
it.

Since the pool saturates by 8 workers while sealing measures 431 to 438 MiB/s
single-threaded and the pool reached 5.07x locally, the ceiling here is
something other than worker count. The unsealing measurement points the same
way: 1.34x with 16 workers, with a fitted fixed cost of 0.10 s, so not startup
either. **HYPOTHESIS, not measured: memory bandwidth, taxed further by TDX
memory encryption.** A control on a non-confidential instance would test it.

## Why 4 workers and below are INVALID

At `--commit-every 400` and 55 ms per step the commit interval is about 22 s,
which is the same order as phase two. So as workers fall and phase two grows,
a commit is always in flight, the next is skipped, and the measurement stops
describing the requested cadence.

The `w4` record shows it plainly: `commits: 1`, `skipped_in_flight: 1`, and
`phase_two_ms: [0.006]`. A 1.819 GiB commit did not complete in six
microseconds; that is a drain recording a handle that had already finished. The
derived overhead of 0.99 percent for that point is arithmetic on a phase two of
zero and means nothing.

`w2` and `w1` were killed before completing, because phase two grows as workers
fall, so they were guaranteed to fail the same way and there was no reason to
spend the instance time.

**The sweep needs an interval that exceeds phase two at its SLOWEST point, not
its fastest.** At one worker, sealing 1.819 GiB at roughly 437 MiB/s is about
4.3 s plus digest and upload, so phase two could reach 30 to 40 s and the
interval should be at least 1200 steps, around 66 s. Redesign accordingly
before rerunning.

## This vindicates the guard added the same day

`analyse` now withholds `contention_factor` whenever a commit was skipped or
fewer than 20 contended steps were sampled, recording the reason and keeping the
rejected value under `contention_factor_unreliable_value`. That guard postdates
these files, so `w4` still carries a published factor of 1.270 next to a phase
two of zero. Re-running these points against the current harness would refuse
`w4` automatically, which is the outcome the guard exists for.
