#!/usr/bin/env python3
"""RQ2's cryptographic share of recovery, recomputed against a MEASURED read rate.

The previous version of this ratio, `results_raw/rq2_recovery_ratio_measured_unseal.json`,
carried one substituted term and said so in its own body: the download seconds came
from an object-store *write* rate, with the note "reads are usually faster, which
would RAISE the percentage". That was the honest guess available at the time. It
was wrong in both magnitude and sign.

`scripts/download_rate.py` has since measured the read direction on the same
instance and the same bucket: 172.6 MiB/s serially, and concurrency is worth
0.92x, so serial IS the best case. Reads are not faster than writes here; they
are roughly a quarter of the eight-stream write rate. The download term therefore
more than doubles, the denominator grows, and the cryptographic share FALLS.

This script recomputes every row of that table with the measured read rate
substituted for the guessed one, changing nothing else. Every other input is
carried over unmodified from the file it supersedes, so the delta is attributable
to the one term.

The two recovery paths are kept, because the range the paper quotes spans them:
`as_implemented` is the path as first written, hashing every shard twice, and
`pooled_unseal_single_hash` is the path after both fixes. Reporting both is what
makes the range a statement about implementations rather than about uncertainty.

Usage:
    rq2_ratio.py OUT.json

Refuses to overwrite OUT.json, as the rest of this project does.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(HERE, "results_raw")
MIB_PER_GIB = 1024.0

PRIOR = "rq2_recovery_ratio_measured_unseal.json"
DOWNLOAD = "download_rate_gcp.json"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    out_path = sys.argv[1]
    if os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 1

    with open(os.path.join(RAW, PRIOR)) as fh:
        prior = json.load(fh)
    with open(os.path.join(RAW, DOWNLOAD)) as fh:
        dl = json.load(fh)

    state_gib = prior["state_gib"]
    mi = prior["measured_inputs"]
    terms = prior["term_seconds"]
    provision_s = mi["provision_s"]
    attest_s = mi["key_release_plus_quote_plus_receipt_s"]

    # The best measured read rate across every mode, which on this store is the
    # serial one. Taking the best is the conservative choice for the share we
    # report: a faster download shrinks the denominator and RAISES the
    # cryptographic percentage, so this does not flatter the result.
    best_read = max(r["mib_per_s"] for r in dl["runs"])
    download_s = state_gib * MIB_PER_GIB / best_read

    # The numerator is every cryptographic addition, which is what the original
    # target was about: unsealing, hashing, attestation, key release, and receipt
    # verification. The superseded file folded the last three into crypto_s and
    # this one keeps that convention, so the two tables differ in one term only.
    paths = {
        "as_implemented": terms["unseal_serial"] + terms["hash_twice"] + attest_s,
        "pooled_unseal_single_hash": (terms["unseal_pooled"] + terms["hash_once"]
                                      + attest_s),
    }

    rows = []
    for name, crypto_s in paths.items():
        total = provision_s + download_s + crypto_s
        rows.append({
            "recovery_path": name,
            "download_rate_case": "measured_read_best_of_all_modes",
            "download_mib_s": best_read,
            "download_s": download_s,
            "crypto_s": crypto_s,
            "_crypto_includes": "unseal + hash + quote + key release + receipt",
            "provision_s": provision_s,
            "attest_key_receipt_s": attest_s,
            "total_s": total,
            "crypto_pct_of_recovery": 100.0 * crypto_s / total,
            "_denominator_note": (
                "Re-sharding is NOT included: it is the one term of the original "
                "decomposition still unmeasured. It sits in the denominator only, "
                "so every share here is an UPPER bound."),
        })

    lo = min(r["crypto_pct_of_recovery"] for r in rows)
    hi = max(r["crypto_pct_of_recovery"] for r in rows)
    prior_lo = min(r["crypto_pct_of_recovery"] for r in prior["rows"])
    prior_hi = max(r["crypto_pct_of_recovery"] for r in prior["rows"])

    doc = {
        "_supersedes": (
            f"results_raw/{PRIOR}, which is KEPT unchanged. That file substituted "
            "an object-store WRITE rate for the download term and predicted, in "
            "writing, that measuring the read direction would RAISE the share. "
            "The read direction has now been measured and it does the opposite."),
        "_headline": (
            f"With the download term measured rather than substituted, the "
            f"cryptographic share of recovery is {lo:.0f} to {hi:.0f} percent, "
            f"down from {prior_lo:.0f} to {prior_hi:.0f}. The share fell because "
            f"the denominator grew: reads on this store run at "
            f"{best_read:.1f} MiB/s and do not benefit from concurrency, so a "
            f"{state_gib} GiB download is {download_s:.0f} s rather than the 23 "
            f"to 53 s a write rate implied. The under-10-percent target remains "
            "out of reach, and the reason is unchanged: a tenth of a recovery "
            "whose platform terms alone are "
            f"{provision_s + download_s:.0f} s is smaller than the unsealing."),
        "state_gib": state_gib,
        "measured_inputs": {
            **{k: v for k, v in mi.items()},
            "download_read_mib_s": best_read,
            "_download_source": (
                "results_raw/download_rate_gcp.json, best of serial and 8- and "
                "16-thread reads at 1 GiB and 64 MiB object sizes. Best is the "
                "SERIAL figure: concurrency is worth 0.92x on reads here, against "
                "5.7x on writes."),
        },
        "term_seconds": {**terms, "download": download_s},
        "rows": rows,
        "what_changed_and_why_it_matters": (
            "Only the download term changed. The direction is the point: the "
            "superseded file reasoned that reads are usually faster than writes, "
            "which is true of many stores and false of this one. A projection "
            "about a platform term is not a measurement of it, and this is the "
            "third time in this evaluation that substituting a related rate for "
            "the one actually wanted moved a headline number."),
        "consequence": (
            f"Report {lo:.0f} to {hi:.0f} percent. Do NOT report 26 to 41 "
            "percent, which rested on a write rate, and do NOT report 14 to 18, "
            "which rested on a borrowed pool speedup. Both are superseded."),
        "provenance": {
            "script": "scripts/rq2_ratio.py",
            "inputs": [f"results_raw/{PRIOR}", f"results_raw/{DOWNLOAD}"],
        },
    }

    with open(out_path, "w") as fh:
        json.dump(doc, fh, indent=1)

    print(f"download {best_read:.1f} MiB/s -> {download_s:.1f} s for {state_gib} GiB\n")
    print(f"{'path':<28}{'crypto s':>10}{'total s':>10}{'share':>9}")
    for r in rows:
        print(f"{r['recovery_path']:<28}{r['crypto_s']:>10.1f}"
              f"{r['total_s']:>10.1f}{r['crypto_pct_of_recovery']:>8.1f}%")
    print(f"\nrange {lo:.1f} to {hi:.1f} percent, was {prior_lo:.1f} to {prior_hi:.1f}")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
