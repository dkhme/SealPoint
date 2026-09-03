"""Two-instance coordinated commit driver (paper Section 4, multi-rank).

This is the piece that makes the "two a3-highgpu-1g instance" testbed a real
experiment rather than a layout label. Each rank runs on its own confidential
VM, joins a genuine ``torch.distributed`` group, seals ONLY its own shards at a
disjoint global index range, and rank 0 folds every rank's fragment into ONE
manifest with EXACTLY ONE anchor append (the atomic commit point). Recovery
then reconstructs the whole cross-rank set.

Launch with torchrun, one process per VM, for example on rank 0 (MASTER):

    torchrun --nnodes=2 --node_rank=0 --nproc_per_node=1 \
        --master_addr=<rank-0 private IP> --master_port=29500 \
        -m sealpoint.bench.distributed_commit \
        --backend gloo --shards-per-rank 8 --shard-mib 16 \
        --gcs-bucket $SEALPOINT_BUCKET --gcs-project $SEALPOINT_PROJECT \
        --anchor <ccf endpoint> --out results_raw/distributed_commit_gcp.json

and the mirror command on rank 1 with ``--node_rank=1``.

IMPORTANT (honest gate): a genuine two-VM run needs the live network anchor
(CCF or Nimble). Two separate VMs cannot share a ``LocalFileAnchor`` file, so
this driver REFUSES to run across more than one host with the local test
double. Build the live anchor first (docs/unfunded_work_plan.md Item 3 and
docs/two_instance_experiment_plan.md P1). The local double is accepted only
when every rank reports the same hostname, i.e. a single-host smoke.

The job key defaults to a deterministic bench stand-in derived from the job id.
``--key-source kms`` instead unwraps K_J from Cloud KMS through
``sealpoint/keyrelease.py``, which is what an instance run uses. Either way this
driver makes NO attestation claim: the KMS path was descoped to an ordinary
IAM-authorized service account, for the platform reasons keyrelease.py sets out,
so a run's provenance carries ``attested: false`` and says why.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import socket

from .. import pipeline
from ..anchor import LocalFileAnchor
from ..crypto import Sealer
from ..keyrelease import KeyReleaseConfig, bench_job_key, release_job_key
from ..recovery import recover
from .cloud_commit import (_build_anchor as _cc_build_anchor, _build_store,
                          _gcp_metadata, _gpu_provenance)


def _bench_job_key(job_id: str) -> bytes:
    """Deterministic 32-byte stand-in so every rank derives the same key.

    NOT a security mechanism: deployment releases K_J via Cloud KMS. Kept as a
    name because earlier runs were recorded through it; the definition now
    lives in ``keyrelease.bench_job_key`` so that ``--key-source bench`` and
    this function cannot drift apart and silently make two runs incomparable.
    """
    return bench_job_key(job_id)


def _release_key(args, provenance: dict) -> bytes:
    """Obtain K_J for this run, recording how, and failing closed.

    A failure here is deliberately fatal rather than falling back to the bench
    stand-in: a run that could not get the real key must not quietly produce
    numbers under a different key and be compared with runs that did.
    """
    cfg = KeyReleaseConfig(
        source=args.key_source,
        job_id=args.job_id,
        kms_key=args.kms_key,
        wrapped_key_path=args.wrapped_key,
        expected_key_digest_hex=args.job_key_digest,
    )
    return release_job_key(cfg, provenance=provenance)


def _make_shards(rank: int, n: int, shard_bytes: int) -> list[bytes]:
    """Deterministic per-rank plaintext shards, so recovery equality is
    checkable by comparing plaintext digests gathered across ranks."""
    out = []
    for i in range(n):
        seed = f"rank{rank}-shard{i}-".encode()
        out.append((seed * (shard_bytes // len(seed) + 1))[:shard_bytes])
    return out


def _build_anchor(args):
    """The anchor named by ``--anchor``: ``local`` for the test double, or a
    path to a JSON anchor description giving a live receipt-verifying CCF
    client or a QuorumAnchor across several.

    Delegates to ``cloud_commit._build_anchor``, which holds the single
    definition and documents the description schema. Two copies of an
    anchor-construction function is exactly the kind of duplication that
    drifts, and a drift here would mean one benchmark pinning the service
    identity while the other quietly did not. The multi-host guard in
    ``main()`` is what refuses the local double across two VMs; this function
    only builds what it was asked for.
    """
    return _cc_build_anchor(args, [])


class _CountingAnchor:
    """Delegating anchor that counts the append calls made on THIS rank.

    The one-append-per-commit gate was previously checked by reading the
    ``LocalFileAnchor`` ledger file. That is a property of one realization
    rather than of the protocol, and the file does not exist at all when the
    anchor is the live CCF service, so the gate could only ever have passed on
    the test double it was supposed to be replacing.

    Counting calls works for every realization, and counting them per rank is
    strictly stronger than reading a ledger: a ledger line does not say which
    rank wrote it, so a defect that let a non-zero rank append as well would
    have been invisible. Summing the per-rank counts and requiring one is the
    claim Section 4 actually makes.
    """

    def __init__(self, inner):
        self.inner = inner
        self.appends = 0

    def append(self, record):
        self.appends += 1
        return self.inner.append(record)

    def verify_receipt(self, receipt):
        return self.inner.verify_receipt(receipt)

    def proven_prefix(self, receipt):
        return self.inner.proven_prefix(receipt)

    def __getattr__(self, name):
        # describe(), independent_domains, and anything else the report or the
        # recovery path reaches for belongs to the realization.
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)


def _realization(anchor) -> str:
    """Name of the anchor realization, seeing through the counting wrapper.

    The report must never say ``_CountingAnchor``: `anchor_realization` is the
    gate a referee reads to know whether the run used the live service or the
    test double, so it has to name the thing that actually appended.
    """
    inner = getattr(anchor, "inner", anchor)
    return type(inner).__name__


def main() -> None:
    import torch.distributed as dist

    ap = argparse.ArgumentParser(description="SealPoint two-instance commit driver")
    ap.add_argument("--backend", default="gloo", choices=["gloo", "nccl"])
    ap.add_argument("--shards-per-rank", type=int, default=8)
    ap.add_argument("--shard-mib", type=int, default=16)
    ap.add_argument("--job-id", default="sealpoint-dist")
    ap.add_argument("--epoch", type=int, default=0)
    ap.add_argument("--incarnation", type=int, default=0)
    ap.add_argument("--step", type=int, default=1000)
    # store selection (same flags as cloud_commit so _build_store accepts args)
    ap.add_argument("--gcs-bucket")
    ap.add_argument("--gcs-project")
    ap.add_argument("--gcs-prefix", default="dist/")
    ap.add_argument("--retry-deadline", type=float, default=30.0)
    ap.add_argument("--local-store-dir")
    ap.add_argument("--metadata-timeout", type=float, default=1.0)
    # anchor: local test double for single-host smoke; a live endpoint is P1.
    ap.add_argument("--anchor", default="local",
                    help="'local' (single-host smoke only) or a live endpoint (not built yet)")
    ap.add_argument("--anchor-path", default="/tmp/sealpoint_dist_ledger")
    # K_J: the bench stand-in by default so a local smoke needs no project;
    # 'kms' on an instance. See sealpoint/keyrelease.py for what 'kms' does and
    # does not prove.
    ap.add_argument("--key-source", default="bench", choices=["bench", "kms"])
    ap.add_argument("--kms-key",
                    help="full Cloud KMS resource name, projects/P/locations/L"
                         "/keyRings/R/cryptoKeys/K (--key-source kms)")
    ap.add_argument("--wrapped-key",
                    help="path to the KMS ciphertext of K_J (--key-source kms)")
    ap.add_argument("--job-key-digest",
                    help="pinned sha256(K_J) hex; released material that does "
                         "not match it is refused")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    dist.init_process_group(backend=args.backend)
    rank = dist.get_rank()
    world = dist.get_world_size()

    hostname = socket.gethostname()
    # Enforce the honest anchor gate: reject the local double across hosts.
    hosts = [None] * world
    dist.all_gather_object(hosts, hostname)
    distinct_hosts = len(set(hosts))
    if distinct_hosts > 1 and isinstance(_peek_anchor_kind(args), str) \
            and args.anchor == "local":
        if rank == 0:
            print("REFUSING: multi-host run with the LocalFileAnchor test "
                  "double. Two VMs cannot share a local ledger; point --anchor "
                  "at the live CCF/Nimble service (build P1) first.")
        dist.barrier()
        dist.destroy_process_group()
        raise SystemExit(2)

    store, store_label, _ = _build_store(args, caveats=[])
    anchor = _CountingAnchor(_build_anchor(args))
    key_release: dict = {}
    job_key = _release_key(args, key_release)

    # THE COMMIT EPOCH MUST BE AGREED ACROSS RANKS, NOT READ INDEPENDENTLY.
    # Every rank derives its sealing key by HKDF over (job key, epoch,
    # incarnation), so two ranks holding different epochs seal under different
    # keys, and recovery then fails on the FIRST shard written by the other
    # rank with "shard failed authenticated decryption". That is a key-agreement
    # failure wearing the costume of a corruption, and it is what happened on
    # 2026-08-08 when the launcher had each host read latest_epoch_hint() for
    # itself: a peer's admission landed between the two reads.
    #
    # Any single rank's read is a LOWER BOUND on the ledger maximum, because the
    # ledger only grows, so the maximum across ranks is the value they can all
    # agree on without another round trip to the service. `--epoch 0` asks for
    # this derivation, matching the convention in fsdp_overhead.py; a non-zero
    # --epoch is honoured verbatim so a caller can still pin one.
    commit_epoch = args.epoch
    if commit_epoch == 0:
        views: list = [None] * world
        dist.all_gather_object(views, max(0, anchor.latest_epoch_hint()))
        commit_epoch = max(v for v in views if v is not None)
        if rank == 0 and len(set(views)) > 1:
            print(f"NOTE: ranks read different ledger epochs {views}; "
                  f"agreed on {commit_epoch}. This is the race the maximum "
                  "exists to absorb, not an error.")

    sealer = Sealer(job_key, args.job_id, epoch=commit_epoch,
                    incarnation=args.incarnation)

    shard_bytes = args.shard_mib * 1024 * 1024
    shards = _make_shards(rank, args.shards_per_rank, shard_bytes)
    plain_digests = [hashlib.sha256(s).hexdigest() for s in shards]
    shard_indices = [pipeline.rank_shard_index(rank, world, i)
                     for i in range(len(shards))]

    result = pipeline.commit_global(
        sealer, store, anchor, step=args.step, shards=shards, rank=rank,
        world_size=world,
        layout={"world_size": world}, barrier=dist.barrier)

    prov = {
        "rank": rank,
        "hostname": hostname,
        "shard_indices": shard_indices,
        "n_shards": len(shards),
        "plain_digests": plain_digests,
        "gcp": _gcp_metadata(args.metadata_timeout),
        "gpu": _gpu_provenance(),
        # Appends made by THIS rank. Gathered so the gate can require that the
        # whole group made exactly one, which is the atomic-commit-point claim.
        "anchor_appends": anchor.appends,
        # The epoch THIS rank sealed under. Gathered so the report records that
        # the ranks agreed: a set of size greater than one here would mean two
        # sealing keys and an unrecoverable commit, which is the failure the
        # agreement step above exists to prevent.
        "commit_epoch": commit_epoch,
        # How THIS rank got K_J. Gathered per rank on purpose: two ranks
        # releasing the key as two distinct principals is the observable the
        # key-release step is validated on, and it only exists per rank.
        "key_release": key_release,
    }
    gathered = [None] * world
    dist.all_gather_object(gathered, prov)

    if rank == 0:
        report = _rank0_verify_and_report(args, store, store_label, anchor,
                                          job_key, world, gathered, result)
        print(json.dumps(report["gates"], indent=2))
        if args.out:
            with open(args.out, "w") as f:
                json.dump(report, f, indent=2)
            print(f"wrote {args.out}")

    dist.barrier()
    dist.destroy_process_group()


def _peek_anchor_kind(args) -> str:
    return "local" if (not args.anchor or args.anchor == "local") else "live"


def _rank0_verify_and_report(args, store, store_label, anchor, job_key, world,
                             gathered, result) -> dict:
    """Rank 0: check the validity gates against this single run and reconstruct
    the whole cross-rank set. Every gate is a concrete, referee-checkable fact."""
    # One anchor append per global commit, counted from what every rank
    # actually called rather than read out of a test double's ledger file.
    n_commit = sum(g.get("anchor_appends", 0) for g in gathered)
    realization = _realization(anchor)

    # When the anchor IS the local double, cross-check the call count against
    # the on-disk ledger: two independent views agreeing is worth the six lines,
    # and this is the only realization where the second view exists.
    ledger_commits = None
    if realization == "LocalFileAnchor":
        try:
            with open(args.anchor_path) as f:
                lines = [json.loads(x) for x in f.read().splitlines() if x]
            ledger_commits = sum(1 for L in lines
                                 if L["record"]["type"] == "commit"
                                 and L["record"]["step"] == args.step)
        except FileNotFoundError:
            ledger_commits = None

    # cross-rank recovery reconstructs every rank's exact plaintext
    rs = recover(job_key, args.job_id, tuple(f"w{r}" for r in range(world)),
                 tuple("att" for _ in range(world)), anchor, store)
    expected = {}
    for g in gathered:
        for index, digest in zip(g["shard_indices"], g["plain_digests"]):
            expected[index] = digest
    got = {index: hashlib.sha256(plain).hexdigest()
           for index, plain in zip(sorted(expected), rs.shards)}
    recover_matches = got == expected

    instance_ids = [g["gcp"].get("instance_name") or g["gcp"].get("instance_id")
                    for g in gathered]
    hostnames = [g["hostname"] for g in gathered]

    # Key release, per rank. `principals` is None-valued under --key-source
    # bench, which is why the gate below requires the kms source before it
    # asserts anything: a bench run must not be able to satisfy it.
    releases = [g.get("key_release") or {} for g in gathered]
    principals = [r.get("principal") for r in releases]
    kms_everywhere = all(r.get("key_source") == "kms" for r in releases)

    gates = {
        "world_size": world,
        "distinct_ranks": len({g["rank"] for g in gathered}) == world,
        "distinct_hostnames": len(set(hostnames)) == world,
        "distinct_instance_ids": (len(set(instance_ids)) == world
                                  and all(instance_ids)),
        "one_anchor_append_per_commit": n_commit == 1,
        # A single sealing epoch across the group. False means two sealing keys,
        # which recovery reports as an authenticated-decryption failure on the
        # first shard belonging to another rank rather than as a key-agreement
        # problem, so it is worth asserting directly.
        "one_commit_epoch_across_ranks":
            len({g.get("commit_epoch") for g in gathered}) == 1,
        "commit_epoch": sorted({g.get("commit_epoch") for g in gathered}),
        "anchor_appends_by_rank": [g.get("anchor_appends") for g in gathered],
        "anchor_appends_in_ledger": ledger_commits,
        "anchor_realization": realization,
        "committed": bool(result.committed) if result else None,
        "cross_rank_recover_matches": recover_matches,
        "n_recovered_shards": len(rs.shards),
        "expected_total_shards": sum(g["n_shards"] for g in gathered),
        "key_source": sorted({r.get("key_source") for r in releases}),
        "key_released_every_rank": all(r.get("released") for r in releases),
        "distinct_key_principals": (kms_everywhere
                                    and len(set(principals)) == world
                                    and all(principals)),
        "key_release_attested": any(r.get("attested") for r in releases),
    }
    gates["distinct_instance_ids_note"] = (
        "distinct_hostnames/instance_ids are the two-trust-domain gates; they "
        "are False on a single-host smoke and MUST be True on the real two-VM "
        "run. anchor_realization MUST NOT be LocalFileAnchor on the real run.")
    gates["key_release_note"] = (
        "distinct_key_principals is the key-release gate and requires "
        "--key-source kms on every rank. key_release_attested is expected to "
        "be False: the release is authorized by IAM, not by an attestation "
        "(keyrelease.py explains the platform limit). Do not read a True in "
        "distinct_key_principals as evidence of attested release.")

    # The domain count travels with every record, because a quorum spanning
    # one trust domain does not survive an adversary who owns that domain and
    # a reader must not have to go looking for that caveat.
    if hasattr(anchor, "describe"):
        gates["anchor_quorum"] = anchor.describe()
        gates["independent_domains"] = getattr(anchor, "independent_domains",
                                               None)
    else:
        gates["independent_domains"] = 1 if realization == "CCFAnchor" else None
    return {"gates": gates, "store": store_label,
            "provenance_by_rank": gathered}


if __name__ == "__main__":
    main()
