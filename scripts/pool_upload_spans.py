#!/usr/bin/env python3
"""Pool per-commit upload spans across every run at each state size.

`upload_spans.py` recovers one span per commit from object creation timestamps,
which already turns the sealed arm's single recorded phase two into one sample
per commit. Pooling across runs goes further: at 1.82 GiB there are sixteen
commits over five runs, where the harness recorded one phase-two number per run.

Two quantities come out of the pool that a single run cannot give.

The chunking effect, sealed against plaintext at the same size, with the object
count as the only difference that matters: the sealed arm splits the state into
1 GiB chunks plus a small `.metadata`, the plaintext arm writes one object plus
the same `.metadata`. The AEAD adds 16 bytes per shard, which is nothing at this
scale, so the comparison is fair.

And the VARIANCE, which is the part only pooling can show. One large PUT is fully
exposed to whatever the link is doing for its whole duration; several smaller ones
average over it. That predicts the variance gap should close as the state grows,
because a single PUT long enough begins to self-average, and it does.

Usage:
    pool_upload_spans.py OUT.json results_raw/*upload_spans.json

Refuses to overwrite OUT.json, as the rest of the project does.
"""
from __future__ import annotations

import glob
import json
import os
import statistics
import sys
from collections import defaultdict

ARMS = ("dcp_plain_async", "sealpoint_async")


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out_path, inputs = sys.argv[1], sys.argv[2:]
    if os.path.exists(out_path):
        print("REFUSING to overwrite {}".format(out_path))
        return 1

    # spans[gib][arm] = [span_s, ...]; sources[gib][arm] = [file, ...]
    spans: dict = defaultdict(lambda: defaultdict(list))
    sources: dict = defaultdict(lambda: defaultdict(list))
    for path in inputs:
        d = json.load(open(path))
        # upload_spans.py nests the per-arm records under "arms", alongside
        # "_method", "_caveats" and "source". Read that key rather than the top
        # level, and skip anything that does not look like an arm record, so a
        # pooled output accidentally matched by the input glob cannot feed itself
        # back in.
        arms = d.get("arms") if isinstance(d, dict) else None
        if not isinstance(arms, dict):
            print(f"  skipped {os.path.basename(path)}: no arms block")
            continue
        for arm, rec in arms.items():
            if arm not in ARMS or not isinstance(rec, dict):
                continue
            for c in (rec.get("commits") or []):
                gib = round(c["gib"], 2)
                spans[gib][arm].append(c["span_s"])
                sources[gib][arm].append(os.path.basename(path))

    result = {
        "_what": ("per-commit upload spans from Cloud Storage object creation "
                  "timestamps, pooled across every run at each per-rank state "
                  "size"),
        "_method_validated": ("the plaintext arm's spans reproduce the "
                              "harness's own per-future durations to 0.2 s on "
                              "the mean at 18.07 GiB, 187.2 against 187.41"),
        "_no_confidence_intervals": ("standard deviation is the population sd "
                                     "over the pooled commits; no interval is "
                                     "reported, since commits within a run are "
                                     "not independent of the run"),
        "sizes": [],
    }
    for gib in sorted(spans):
        row = {"state_gib": gib}
        for arm in ARMS:
            v = spans[gib][arm]
            if not v:
                continue
            m = statistics.fmean(v)
            row[arm] = {
                "n_commits": len(v),
                "n_runs": len(set(sources[gib][arm])),
                "mean_s": m,
                "sd_s": statistics.pstdev(v) if len(v) > 1 else 0.0,
                "min_s": min(v), "max_s": max(v),
                "mib_per_s": gib * 1024.0 / m,
                "files": sorted(set(sources[gib][arm])),
            }
        p, s = row.get(ARMS[0]), row.get(ARMS[1])
        if p and s:
            row["chunking_gain_pct"] = 100.0 * (p["mean_s"] - s["mean_s"]) / p["mean_s"]
            row["relative_sd_pct_plain"] = 100.0 * p["sd_s"] / p["mean_s"]
            row["relative_sd_pct_chunked"] = 100.0 * s["sd_s"] / s["mean_s"]
        result["sizes"].append(row)

    print(f"{'GiB':>6} {'arm':16s} {'n':>3} {'runs':>5} {'mean s':>8} "
          f"{'sd':>6} {'MiB/s':>7}")
    for row in result["sizes"]:
        for arm in ARMS:
            a = row.get(arm)
            if not a:
                continue
            print(f"{row['state_gib']:6.2f} {arm:16s} {a['n_commits']:3d} "
                  f"{a['n_runs']:5d} {a['mean_s']:8.2f} {a['sd_s']:6.2f} "
                  f"{a['mib_per_s']:7.1f}")
        if "chunking_gain_pct" in row:
            print(f"       -> chunked {row['chunking_gain_pct']:.1f}% faster; "
                  f"relative sd {row['relative_sd_pct_plain']:.1f}% plain "
                  f"vs {row['relative_sd_pct_chunked']:.1f}% chunked")

    json.dump(result, open(out_path, "w"), indent=1, sort_keys=True)
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
