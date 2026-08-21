# RQ1a depends on the buffer size, and 9.43x was measured at a favourable one

Measured 2026-07-31 on `sealpoint-w0` (`a3-highgpu-1g`, Intel TDX, 26 vCPU),
`cryptography` 49.0.0. Raw data in `aead_size_sweep_gcp.json`.

| buffer | AES-256-GCM | AES-256-GCM-SIV | ratio |
|---|---|---|---|
| 1 MiB | 9334.6 MiB/s | 533.2 MiB/s | 17.51x |
| 4 MiB | 7626.6 MiB/s | 541.8 MiB/s | 14.08x |
| 16 MiB | 5684.7 MiB/s | 539.3 MiB/s | 10.54x |
| 64 MiB | 1516.4 MiB/s | 431.7 MiB/s | **3.51x** |

## What this changes

**There is no single ratio.** The published RQ1a figure of 9.43x came from
`commit_cost_gcp.json`, which sealed 512 MiB in 32 shards, so 16 MiB per shard,
and 16 MiB is where this sweep gives 10.54x. The two agree. But the ratio is not
a property of the two modes: it is a property of the size at which they are
compared.

**GCM-SIV is flat and GCM is not.** SIV holds 533 to 541 MiB/s from 1 to 16 MiB
and falls only to 432 at 64 MiB. GCM falls from 9335 to 1516 MiB/s over the same
range, a factor of six. Flatness in SIV means per-call and per-shard Python
overhead is negligible, so 530 MiB/s is the genuine throughput of the primitive
here. The collapse in GCM is what a memory-bound kernel looks like once the
buffer stops fitting in cache; SIV is already slow enough to stay compute-bound
throughout.

**So the honest comparison is at the shard size the system actually uses.** The
FSDP commits measured this batch produced 2 shards of about 0.91 GiB each, far
above 64 MiB, where GCM is already memory-bound and the ratio is 3.51x or lower.
**Report the price of misuse resistance as about 3.5x at a 64 MiB shard, with
the shard size stated, and note that it falls further as shards grow.** Do not
report 9.43x without saying it was measured at 16 MiB shards.

## What it also corrects

`docs/protocol_vs_implementation_cost.md` section 2.1 hypothesised that the gap
was largely `cryptography` failing to reach a hardware-accelerated carry-less
multiply path. That attribution is wrong on two counts:

1. `cryptography` 49.0.0 here is built against a **bundled OpenSSL 4.0.1**, not
   the system's OpenSSL 3.0.13, and OpenSSL has had `AES-256-GCM-SIV` in its
   default provider since 3.2. So the call reaches a real, current
   implementation rather than a fallback in the binding.
2. Part of the apparent gap was never an implementation deficit at all: it was
   the comparison size.

The residual gap at a matched, memory-bound size is 3.51x against the roughly 2x
that RFC 8452 implementations are generally reported to cost, which is a much
smaller thing to explain and no longer an embarrassment.

Still worth doing, and now better targeted: benchmark another RFC 8452
implementation at 64 MiB and above. The system `openssl` binary cannot help
(3.0.13 offers AES-256-SIV, which is RFC 5297 and CMAC-based, a different
algorithm), so this needs either a build exposing OpenSSL 4's CLI or a Rust
`aes-gcm-siv` binding.
