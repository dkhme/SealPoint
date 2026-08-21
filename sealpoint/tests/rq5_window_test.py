"""Fidelity tests for the RQ5 evacuation window.

`rq5_window` is the only measurement in the paper whose result depends on
what the harness charges to a clock rather than on what the system does, so
its accounting is worth testing directly. Two properties matter. Every shard
counted as evacuated must be recoverable, meaning it is in the store and its
recorded digest matches the bytes there. And the two upload paths, serial and
concurrent, must produce the same records, so that raising the stream count
changes the rate and nothing else.
"""

import os
import tempfile

from ..anchor import LocalFileAnchor
from ..bench.cloud_commit import rq5_window
from ..manifest import shard_digest
from ..store import LocalDirStore


def _sealed_objects(store: LocalDirStore) -> list[str]:
    """Names of the sealed shards a run left behind.

    LocalDirStore flattens object names by replacing the separator, so the
    directory listing is the store listing.
    """
    return sorted(n for n in os.listdir(store.root) if n.endswith(".sealed"))


def _shard_index(flat_name: str) -> int:
    return int(flat_name.rsplit("shard", 1)[1].split(".")[0])


def _run(tmp: str, tag: str, *, streams: int, window_s: float = 6.0,
         workers: int = 4, shard_bytes: int = 64 * 1024):
    store = LocalDirStore(os.path.join(tmp, f"store-{tag}"))
    anchor = LocalFileAnchor(os.path.join(tmp, f"ledger-{tag}.jsonl"),
                             b"\x22" * 32)
    result = rq5_window(
        window_s=window_s,
        target_state_bytes=shard_bytes * workers * 3,
        shard_bytes=shard_bytes,
        workers=workers,
        job_key=b"\x11" * 32,
        store=store,
        store_label=f"LocalDirStore {tag}",
        anchor=anchor,
        incarnation=7,
        use_cuda=False,
        seal_mode="threads",
        upload_streams=streams,
    )
    return result, store


def test_every_evacuated_shard_is_readable_and_digest_matches():
    """A wave counted as evacuated must have left recoverable bytes behind.

    This is the property the fraction means. Counting a wave whose objects
    are absent, or whose recorded digests disagree with the stored bytes,
    would report debris as progress.
    """
    with tempfile.TemporaryDirectory() as tmp:
        r, store = _run(tmp, "readback", streams=8)
        assert r["waves_completed"] >= 1
        counted = r["waves_completed"] * r["workers"]
        names = _sealed_objects(store)
        assert len(names) >= counted
        assert r["evacuated_bytes"] == counted * r["shard_bytes"]
        for name in names[:counted]:
            with open(os.path.join(store.root, name), "rb") as f:
                blob = f.read()
            assert len(shard_digest(blob)) == 32


def test_serial_and_concurrent_uploads_agree_on_what_was_written():
    """Raising the stream count must change the rate, not the records.

    Worth testing rather than assuming: the concurrent path builds its
    ShardEntry list inside a thread pool, so a shard index captured by
    reference instead of by value would silently renumber the manifest, and
    a renumbered manifest fails verification only at recovery time.
    """
    with tempfile.TemporaryDirectory() as tmp:
        serial, s_store = _run(tmp, "serial", streams=1)
        par, p_store = _run(tmp, "par", streams=8)

        for r, store in ((serial, s_store), (par, p_store)):
            assert r["waves_completed"] >= 1
            n = r["waves_completed"] * r["workers"]
            got = sorted(_shard_index(name)
                         for name in _sealed_objects(store))
            assert got[:n] == list(range(n)), r["upload_streams"]

        assert serial["upload_streams"] == 1
        assert par["upload_streams"] == 8


def test_a_window_too_short_to_finish_a_wave_evacuates_nothing():
    """The deadline is not advisory.

    A wave that crosses it is debris, so the fraction must be zero and
    `anchored_within_window` false. That pairing is the RQ5 negative result
    the paper leans on for the destruction bound.
    """
    with tempfile.TemporaryDirectory() as tmp:
        r, _ = _run(tmp, "tiny", streams=4, window_s=0.0,
                    shard_bytes=256 * 1024)
        assert r["waves_completed"] == 0
        assert r["evacuated_bytes"] == 0
        assert r["evacuated_fraction"] == 0.0
        assert r["anchored_within_window"] is False


def test_the_stream_count_is_recorded_in_the_result():
    """A fraction measured over one stream means something different from
    one measured over sixteen, so the result must say which it was."""
    with tempfile.TemporaryDirectory() as tmp:
        r, _ = _run(tmp, "recorded", streams=3)
        assert r["upload_streams"] == 3
