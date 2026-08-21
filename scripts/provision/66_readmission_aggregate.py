#!/usr/bin/env python3
"""Aggregate the S1 re-admission episodes into one summary.

    python3 66_readmission_aggregate.py \
        --inputs results_raw/readmission_live_rep*_gcp.json \
        --out results_raw/readmission_live_n5_summary_gcp.json

REPORTS THE MEAN AND THE OBSERVED RANGE. NO CONFIDENCE INTERVALS.

That is not laziness, it is the discipline Section 8 already states for the rest
of the evaluation, in its own words: five runs does not license a
normal-approximation interval, part of the spread observed in this project is
systematic rather than sampling error, and an interval computed across events
within a run would describe one process rather than the configuration. The same
three reasons apply here, so the same treatment applies.

REFUSES TO SUMMARISE AN EPISODE THAT DID NOT MEET ITS GATES.
An episode whose membership did not change, whose epoch did not advance, whose
shard count came back short, whose incarnation keys were not isolated, or which
did not re-commit, is excluded and named. A mean over a set that includes a
failed episode would be a number about the harness rather than about the design,
and the exclusion is recorded in the output rather than performed silently.

CHECKS THAT THE EPISODES WERE INDEPENDENT.
Every episode must carry a distinct job identity, and the incarnation numbers
must differ, because the incarnation is the admission record's ledger index and
two episodes sharing one would mean the ledger issued an index twice or that the
episodes shared a namespace. Either would invalidate the set, so both are
asserted rather than assumed.
"""

from __future__ import annotations

import argparse
import glob
import json
import statistics
import sys

GATES = ("membership_changed", "epoch_advanced", "new_incarnation_key_isolated",
         "resumed_committed")

STAGES = ("attestation_ms", "gpu_attestation_ms", "manifest_catchup_ms",
          "resume_commit_ms")


def _stat(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    if not xs:
        return None
    return {"n": len(xs), "mean": round(statistics.fmean(xs), 3),
            "min": round(min(xs), 3), "max": round(max(xs), 3),
            "range": round(max(xs) - min(xs), 3),
            "values": [round(x, 3) for x in xs]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--inputs", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    paths = []
    for p in a.inputs:
        paths.extend(sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p])
    if not paths:
        print("no input files matched", file=sys.stderr)
        return 1

    kept, excluded = [], []
    for p in paths:
        try:
            d = json.load(open(p))
        except (OSError, json.JSONDecodeError) as exc:
            excluded.append({"file": p, "why": f"unreadable: {exc}"})
            continue
        r = d.get("drill") or {}
        failed = [g for g in GATES if not r.get(g)]
        if r.get("recovered_shards") != r.get("expected_shards"):
            failed.append(
                f"shards {r.get('recovered_shards')}/{r.get('expected_shards')}")
        if failed:
            excluded.append({"file": p, "why": "gates not met: " + ", ".join(failed)})
            continue
        kept.append((p, d, r))

    out = {
        "what_this_is": (
            "S1: the elastic re-admission drill over independent episodes "
            "against the live CCF anchor and a real Cloud Storage bucket. "
            "Aggregated by scripts/provision/66_readmission_aggregate.py."),
        "reporting_discipline": (
            "mean with the OBSERVED RANGE, no confidence intervals, for the "
            "three reasons Section 8 gives: the sample count does not license a "
            "normal-approximation interval, part of this project's observed "
            "spread is systematic rather than sampling error, and an interval "
            "over events inside one episode would describe one process."),
        "n_episodes_kept": len(kept),
        "n_episodes_excluded": len(excluded),
        "excluded": excluded,
        "files": [p for p, _, _ in kept],
    }

    if not kept:
        out["error"] = ("no episode met its gates, so no summary is produced. "
                        "A mean over a failed set would describe the harness.")
        _write(a.out, out)
        return 1

    # Independence checks. Both are properties of the SET, not of any episode.
    jobs = [d.get("job_id") for _, d, _ in kept]
    incs = [r.get("new_incarnation") for _, _, r in kept]
    out["independence"] = {
        "distinct_job_ids": len(set(jobs)) == len(jobs),
        "job_ids": jobs,
        "distinct_incarnations": len(set(incs)) == len(incs),
        "incarnations": incs,
        "why_it_matters": (
            "each episode must own its job namespace, because recovery selects "
            "the newest commit in the proven prefix without filtering by job "
            "identity. Two episodes sharing an incarnation would mean the "
            "ledger issued one index twice or the namespaces overlapped, and "
            "either invalidates the set."),
    }
    if not (out["independence"]["distinct_job_ids"]
            and out["independence"]["distinct_incarnations"]):
        out["error"] = ("the episodes were NOT independent; see independence. "
                        "No mean is reported from a set that shares a namespace.")
        _write(a.out, out)
        return 1

    out["stages_ms"] = {s: _stat([r.get(s) for _, _, r in kept]) for s in STAGES}
    out["wall_ms"] = _stat([d.get("wall_ms") for _, d, _ in kept])

    # Carry the qualitative gates forward, so the summary states the security
    # properties rather than only the timings.
    out["gates_held_in_every_episode"] = {
        g: all(r.get(g) for _, _, r in kept) for g in GATES}
    out["shards_recovered_in_every_episode"] = all(
        r.get("recovered_shards") == r.get("expected_shards") for _, _, r in kept)

    # Evidence strength, per half, carried from the episodes rather than merged.
    tdx_verified = [d.get("joining_worker", {}).get("verified") for _, d, _ in kept]
    gpu = [d.get("gpu_attestation", {}) for _, d, _ in kept]
    out["evidence"] = {
        "tdx_half_third_party_verified": any(bool(v) for v in tdx_verified),
        "tdx_half_note": ("genuine hardware measurements bound to a fresh "
                          "challenge, NOT third-party verified: checking the "
                          "Intel signature needs PCS collateral this artifact "
                          "does not fetch"),
        "gpu_half_attempted_in": sum(1 for g in gpu if g.get("attempted")),
        "gpu_half_succeeded_in": sum(1 for g in gpu if g.get("succeeded")),
        "gpu_half_third_party_verified": all(
            g.get("third_party_verified") for g in gpu if g.get("attempted")),
        "gpu_half_note": ("verified against NVIDIA's published reference values, "
                          "so STRONGER evidence than the TDX half. The two are "
                          "reported separately and must not be described with "
                          "one word."),
        "halves_bound": False,
        "halves_bound_note": ("obtaining both is not binding them, which is what "
                              "the admission predicate requires; the control "
                              "plane still evaluates its predicate over a mock, "
                              "so establishment stays a floor with respect to "
                              "admission"),
    }
    out["key_release"] = {
        "source": sorted({r.get("key_release_source") for _, _, r in kept}),
        "ms": _stat([r.get("key_release_ms") for _, _, r in kept]),
        "note": ("the deterministic bench stand-in, NOT a Cloud KMS release. "
                 "Timing it measures the stand-in. Release remains authorized by "
                 "IAM rather than by attestation; see the D4 row."),
    }

    _write(a.out, out)
    s = out["stages_ms"]
    print(f"kept {len(kept)} episodes, excluded {len(excluded)}")
    for k, v in s.items():
        if v:
            print(f"  {k:>22}: mean {v['mean']:>9.3f}  range "
                  f"{v['min']:.3f} to {v['max']:.3f}")
    return 0


def _write(path: str, obj: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
    print(f"wrote {path}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
