#!/usr/bin/env python3
"""RQ2's partial recovery compositions from the retained measured inputs.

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

This script also incorporates the later measured GPU-evidence total and the
pooled-unseal projection's fitted setup term. The retained derived JSON predates
those two corrections; it remains frozen, while this script is the reproducible
source for the manuscript arithmetic.

The two recovery paths are kept, because the range the paper quotes spans them:
`as_implemented` is the path as first written, hashing every shard twice, and
`pooled_unseal_single_hash` is the path after both fixes. Reporting both is what
makes the range a statement about implementations rather than about uncertainty.

Usage:
    rq2_ratio.py              # print the current composition
    rq2_ratio.py OUT.json     # also write a new derived artifact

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
UNSEAL = "unseal_rates_gcp.json"
GPU = "gpu_attestation_gcp.json"


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else None
    if out_path and os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 1

    with open(os.path.join(RAW, PRIOR)) as fh:
        prior = json.load(fh)
    with open(os.path.join(RAW, DOWNLOAD)) as fh:
        dl = json.load(fh)
    with open(os.path.join(RAW, UNSEAL)) as fh:
        unseal = json.load(fh)
    with open(os.path.join(RAW, GPU)) as fh:
        gpu = json.load(fh)

    state_gib = prior["state_gib"]
    mi = prior["measured_inputs"]
    terms = prior["term_seconds"]
    provision_s = mi["provision_s"]
    evidence_s = (mi["key_release_plus_quote_plus_receipt_s"]
                  + gpu["timing"]["mean_ms"] / 1000.0)

    # The best measured read rate across every mode, which on this store is the
    # serial one. Taking the best is the conservative choice for the share we
    # report: a faster download shrinks the denominator and RAISES the
    # cryptographic percentage, so this does not flatter the result.
    best_read = max(r["mib_per_s"] for r in dl["runs"])
    download_s = state_gib * MIB_PER_GIB / best_read

    # The numerator is every cryptographic addition, which is what the original
    # target was about: unsealing, hashing, attestation, key release, and receipt
    # verification. The superseded file folded quote/key/receipt into crypto_s;
    # this one keeps that convention and adds the later GPU-evidence mean.
    paths = {
        "as_implemented": (terms["unseal_serial"] + terms["hash_twice"]
                           + evidence_s),
        "pooled_unseal_single_hash": (
            unseal["projection"]["pooled_s"] + terms["hash_once"]
            + evidence_s),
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
            "_crypto_includes": (
                "unseal + hash + quote + GPU evidence + key release + receipt"),
            "provision_s": provision_s,
            "admission_evidence_s": evidence_s,
            "total_s": total,
            "crypto_pct_of_recovery": 100.0 * crypto_s / total,
            "_denominator_note": (
                "Anchor append, authenticated history, and re-sharding are not "
                "included. Together with the extrapolated unseal term, that makes "
                "this a partial scenario rather than a bound."),
        })

    lo = min(r["crypto_pct_of_recovery"] for r in rows)
    hi = max(r["crypto_pct_of_recovery"] for r in rows)
    prior_lo = min(r["crypto_pct_of_recovery"] for r in prior["rows"])
    prior_hi = max(r["crypto_pct_of_recovery"] for r in prior["rows"])

    doc = {
        "_supersedes": (
            f"results_raw/{PRIOR}, which is kept unchanged. This composition "
            "uses the measured read rate, includes the later GPU-evidence "
            "measurement, and retains the fitted pooled-unseal setup term."),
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
            "The measured read direction replaces the old write-rate proxy; "
            "the later GPU-evidence mean enters both bars; and the pooled path "
            "keeps the fitted startup term recorded in unseal_rates_gcp.json."),
        "consequence": (
            f"Report {lo:.0f} to {hi:.0f} percent. Do not report 26 to 41 "
            "percent, which rested on a write rate, and do NOT report 14 to 18, "
            "which rested on a borrowed pool speedup. Both are superseded."),
        "provenance": {
            "script": "scripts/rq2_ratio.py",
            "inputs": [f"results_raw/{PRIOR}", f"results_raw/{DOWNLOAD}",
                       f"results_raw/{UNSEAL}", f"results_raw/{GPU}"],
        },
    }

    if out_path:
        with open(out_path, "w") as fh:
            json.dump(doc, fh, indent=1)

    print(f"download {best_read:.1f} MiB/s -> {download_s:.1f} s for {state_gib} GiB\n")
    print(f"{'path':<28}{'crypto s':>10}{'total s':>10}{'share':>9}")
    for r in rows:
        print(f"{r['recovery_path']:<28}{r['crypto_s']:>10.1f}"
              f"{r['total_s']:>10.1f}{r['crypto_pct_of_recovery']:>8.1f}%")
    print(f"\nrange {lo:.1f} to {hi:.1f} percent, was {prior_lo:.1f} to {prior_hi:.1f}")
    if out_path:
        print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
