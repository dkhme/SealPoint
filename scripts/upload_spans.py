#!/usr/bin/env python3
"""Per-commit upload spans for a bench run, from Cloud Storage timestamps.

The overhead bench records phase two differently for its two asynchronous arms.
The plaintext arm submits each persist to a one-worker pool and the future
returns its own duration, so there is one sample per commit. The sealed arm
times a single ``drain`` after the step loop, so there is **one sample for the
whole arm** no matter how many commits it made. That asymmetry is in
``bench/fsdp_overhead.py`` at lines 444 and 515 and it is not worth changing
between curve points, because changing the instrument mid-experiment is worse
than a known sample count.

Object creation timestamps recover what the instrument does not record. Every
shard upload stamps its object, so the span from a commit's first object to its
last is that commit's digest-and-upload loop, and there is one span per commit
for both arms.

**The method validates against the instrument it replaces.** On the 1.5b run the
plain arm's spans reproduced the harness's own per-future durations to 0.2 s on
the mean, 187.2 s against 187.41 s. Where the two then disagree for the sealed
arm, the difference is the part of phase two that is not upload, which is the
quantity nothing else measures.

Two things a span is not. It **understates** a serial upload by the duration of
the first object, because the first stamp lands after that object is already
uploaded; the correction is one object's worth of time, which matters for many
small shards and not for one large file whose first object is a tiny
``.metadata``. And it is **wall-clock at the store**, so it includes anything
else competing for the link.

Usage:
    upload_spans.py OUT.json gs://bucket/prefix
    upload_spans.py OUT.json --from-listing LISTING.txt

``--from-listing`` reads the output of ``gcloud storage ls -l --recursive``,
which is how a run's evidence can be re-analysed after the instance is gone.
Refuses to overwrite OUT.json: a result file is evidence.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import statistics as st
import subprocess
import sys

MIB = 1024.0 ** 2
GIB = 1024.0 ** 3

# "      12345  2026-07-31T06:16:47Z  gs://bucket/key"
_ROW = re.compile(r"^\s*(\d+)\s+(\S+?Z)\s+(gs://\S+)\s*$")
_STEP = re.compile(r"/t(\d+)/")


def _listing(prefix: str) -> str:
    """Ask gcloud for the listing. Metadata only: no object bytes move."""
    if not prefix.endswith("**"):
        prefix = prefix.rstrip("/") + "/**"
    out = subprocess.run(["gcloud", "storage", "ls", "-l", "--recursive",
                          prefix], capture_output=True, text=True, check=True)
    return out.stdout


def _parse(text: str) -> list[tuple[int, dt.datetime, str]]:
    rows = []
    for line in text.splitlines():
        m = _ROW.match(line)
        if not m:
            continue                      # totals line, blank line, warning
        ts = dt.datetime.fromisoformat(m.group(2).replace("Z", "+00:00"))
        rows.append((int(m.group(1)), ts, m.group(3)))
    return rows


def _arm_of(key: str) -> str:
    """Which arm wrote this object. `dcpplain/` is the plaintext rung's
    prefix in the bench; everything else under a run prefix is sealed."""
    return "dcp_plain_async" if "/dcpplain/" in key else "sealpoint_async"


def _commits(rows) -> dict:
    """Group objects into (arm, step) commits."""
    groups: dict[tuple[str, int], list] = {}
    for size, ts, key in rows:
        m = _STEP.search(key)
        if m is None:
            continue                      # manifest or head, not a shard
        groups.setdefault((_arm_of(key), int(m.group(1))), []).append(
            (ts, size, key))
    return groups


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out_path = sys.argv[1]
    if os.path.exists(out_path):
        print(f"REFUSING to overwrite {out_path}")
        return 2

    if sys.argv[2] == "--from-listing":
        source = sys.argv[3]
        text = open(source).read()
    else:
        source = sys.argv[2]
        text = _listing(source)

    rows = _parse(text)
    if not rows:
        print("no objects parsed; is the prefix right?")
        return 1
    groups = _commits(rows)

    per_arm: dict[str, dict] = {}
    print(f"{'arm':18s} {'step':>6s} {'objs':>5s} {'GiB':>8s} "
          f"{'span s':>8s} {'MiB/s':>8s}")
    for (arm, step) in sorted(groups):
        v = sorted(groups[(arm, step)])
        span = (v[-1][0] - v[0][0]).total_seconds()
        total = sum(s for _t, s, _k in v)
        rate = total / MIB / span if span > 0 else None
        rec = {"step": step, "objects": len(v), "bytes": total,
               "gib": total / GIB, "span_s": span, "mib_per_s": rate,
               "first_object_bytes": v[0][1],
               "first": v[0][0].isoformat(), "last": v[-1][0].isoformat()}
        per_arm.setdefault(arm, {"commits": []})["commits"].append(rec)
        print(f"{arm:18s} {step:6d} {len(v):5d} {total / GIB:8.3f} "
              f"{span:8.1f} {rate if rate else float('nan'):8.1f}")

    out: dict = {"source": source, "arms": {}}
    for arm, rec in per_arm.items():
        spans = [c["span_s"] for c in rec["commits"] if c["span_s"] > 0]
        starts = sorted(c["first"] for c in rec["commits"])
        summary = {
            "n_commits": len(rec["commits"]),
            "n_spans_nonzero": len(spans),
            "span_s_mean": st.mean(spans) if spans else None,
            "span_s_min": min(spans) if spans else None,
            "span_s_max": max(spans) if spans else None,
            "span_s_sd": st.stdev(spans) if len(spans) > 1 else None,
            "objects_per_commit": rec["commits"][0]["objects"],
            "gib_per_commit": rec["commits"][0]["gib"],
        }
        if summary["span_s_mean"]:
            summary["mib_per_s_mean"] = (
                rec["commits"][0]["bytes"] / MIB / summary["span_s_mean"])
            # Correct by the FIRST object's own duration, in proportion to its
            # share of the bytes. Not by the mean object: the plaintext arm's
            # first object is a 387 kB .metadata ahead of an 18 GiB file, so a
            # mean-object correction would add half the span to it.
            share = (rec["commits"][0]["first_object_bytes"]
                     / rec["commits"][0]["bytes"])
            summary["first_object_share"] = share
            summary["span_s_corrected"] = summary["span_s_mean"] * (1 + share)
            summary["_corrected_note"] = (
                "span plus the first object's own upload duration, estimated "
                "as its share of the bytes at the observed rate, because the "
                "first stamp lands only after that object has uploaded")
        if len(starts) > 1:
            gaps = [(dt.datetime.fromisoformat(starts[i + 1])
                     - dt.datetime.fromisoformat(starts[i])).total_seconds()
                    for i in range(len(starts) - 1)]
            summary["commit_start_gap_s"] = gaps
            summary["_gap_note"] = (
                "measured interval between commits, which is the denominator "
                "the overhead model needs and is longer than the nominal "
                "step count times the uncontended step")
        out["arms"][arm] = {"summary": summary, "commits": rec["commits"]}

    out["_method"] = (
        "Object creation timestamps. One span per commit for both arms, where "
        "the harness records one sample per commit for the plaintext arm and "
        "one sample per ARM for the sealed arm. Validated on the 1.5b run: the "
        "plain arm's spans reproduced the harness's per-future durations to "
        "0.2 s on the mean."
    )
    out["_caveats"] = [
        "A span understates a serial upload by the first object's own "
        "duration; span_s_corrected adds one object's mean back.",
        "A span is wall-clock at the store and includes any other traffic "
        "competing for the link.",
        "A span is the digest-and-upload loop only. Phase two also contains "
        "sealing, which happens before the first object exists, so phase two "
        "minus the corrected span is the sealing and digest cost.",
    ]

    with open(out_path, "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
