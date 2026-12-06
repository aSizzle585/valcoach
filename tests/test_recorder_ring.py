"""Ring buffer logic on plain files (no ffmpeg): pruning, protection by move/copy, never hard links."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from valcoach.recorder.ring import Ring, Segment, read_manifest


def seg(ring_dir: Path, i: int, dur: float = 2.0, t0: float = 100.0) -> Segment:
    p = ring_dir / f"seg_{i:09d}.ts"
    p.write_bytes(f"segment {i} ".encode() * 50)
    return Segment(i, p, t0 + i * dur, t0 + (i + 1) * dur)


@pytest.fixture
def ring(tmp_path):
    d = tmp_path / "buffer" / "video"
    d.mkdir(parents=True)
    return Ring(d, keep_seconds=10.0)


def feed(ring: Ring, upto: int, start: int = 0) -> None:
    for i in range(start, upto):
        ring.add(seg(ring.dir, i))
        ring.tick()


@pytest.fixture(autouse=True)
def no_hard_links(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("the ring must never hard-link a segment")

    monkeypatch.setattr(os, "link", forbidden)


def test_prune_keeps_only_the_last_keep_seconds(ring):
    feed(ring, 20)  # 40 s of 2 s segments, newest ends at 140
    left = sorted(ring.segments)
    assert left == list(range(15, 20))           # ends 132..140 are within 10 s of 140
    assert sorted(f.name for f in ring.dir.glob("*.ts")) == [f"seg_{i:09d}.ts" for i in left]
    assert ring.pruned == 15 and ring.span() == pytest.approx(10.0)


def test_a_segment_still_being_written_is_never_touched(ring):
    feed(ring, 10)
    writing = ring.dir / "seg_000000010.ts"  # not yet listed by ffmpeg
    writing.write_bytes(b"partial")
    feed(ring, 20, start=11)
    assert writing.exists()


def test_protect_moves_segments_out_and_they_survive_reuse_of_the_name(ring, tmp_path):
    feed(ring, 6)                       # 100..112
    dest = tmp_path / "matches" / "m1" / "retained"
    before = {i: hashlib.sha256(ring.segments[i].path.read_bytes()).hexdigest() for i in (2, 3)}
    p = ring.protect(104.5, 107.5, dest, label="kill")
    assert p.taken == [2, 3] and p.done
    for i in (2, 3):
        kept = dest / f"seg_{i:09d}.ts"
        assert kept.exists() and not (ring.dir / kept.name).exists()
        assert kept.stat().st_nlink == 1
        # ffmpeg reopening and truncating the old name must not affect the kept file
        (ring.dir / kept.name).write_bytes(b"truncated by a later writer")
        assert hashlib.sha256(kept.read_bytes()).hexdigest() == before[i]
    rows = read_manifest(dest)
    assert [(r["index"], r["start"], r["end"], r["label"]) for r in rows] == [(2, 104.0, 106.0, "kill"), (3, 106.0, 108.0, "kill")]


def test_protection_reaching_into_the_future_waits_for_segments(ring, tmp_path):
    feed(ring, 5)                                   # newest end 110
    p = ring.protect(107.0, 115.0, tmp_path / "keep")  # a kill at 111: wants up to 115
    assert p.taken == [3, 4] and not p.done and p in ring.pending
    feed(ring, 30, start=5)                         # recording continues long past the ring length
    assert p.done and p.taken == [3, 4, 5, 6, 7]
    assert all((tmp_path / "keep" / f"seg_{i:09d}.ts").exists() for i in p.taken)


def test_pending_protection_blocks_pruning_until_it_can_be_taken(ring, tmp_path, monkeypatch):
    feed(ring, 5)
    real_replace = os.replace
    calls = {"n": 0}

    def flaky_replace(a, b):  # the file is locked for the first few attempts
        calls["n"] += 1
        if calls["n"] < 4:
            raise PermissionError("in use")
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr("valcoach.recorder.ring.shutil.copyfile",
                        lambda *a, **k: (_ for _ in ()).throw(PermissionError("in use")))
    p = ring.protect(100.0, 102.0, tmp_path / "keep")
    assert p.taken == []
    feed(ring, 12, start=5)        # segment 0 is far outside the ring now, but still wanted
    assert 0 in p.taken and (tmp_path / "keep" / "seg_000000000.ts").exists()


def test_copy_mode_leaves_the_ring_copy_to_be_pruned(ring, tmp_path):
    feed(ring, 4)
    p = ring.protect(100.0, 103.0, tmp_path / "keep", mode="copy")
    assert p.taken == [0, 1]
    assert (ring.dir / "seg_000000000.ts").exists() and (tmp_path / "keep" / "seg_000000000.ts").exists()
    feed(ring, 20, start=4)
    assert not (ring.dir / "seg_000000000.ts").exists()
    assert (tmp_path / "keep" / "seg_000000000.ts").stat().st_nlink == 1


def test_cross_drive_move_falls_back_to_copy_and_delete(ring, tmp_path, monkeypatch):
    feed(ring, 3)

    def exdev(a, b):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(os, "replace", exdev)
    p = ring.protect(100.0, 101.0, tmp_path / "other_drive")
    assert p.taken == [0]
    assert (tmp_path / "other_drive" / "seg_000000000.ts").exists()
    assert not (ring.dir / "seg_000000000.ts").exists()


def test_overlapping_windows_share_and_a_second_destination_gets_its_own_copy(ring, tmp_path):
    feed(ring, 6)
    # the ring holds 102..112 (segment 0 is already pruned)
    a = ring.protect(102.0, 105.0, tmp_path / "a")      # 1, 2
    b = ring.protect(103.0, 107.0, tmp_path / "a")      # 1, 2, 3 (1 and 2 already there)
    c = ring.protect(102.5, 103.5, tmp_path / "c")      # 1, already moved to a/
    assert a.taken == [1, 2] and b.taken == [1, 2, 3] and c.taken == [1]
    assert [r["index"] for r in read_manifest(tmp_path / "a")] == [1, 2, 3]
    assert (tmp_path / "c" / "seg_000000001.ts").read_bytes() == (tmp_path / "a" / "seg_000000001.ts").read_bytes()


def test_window_older_than_the_ring_is_reported(ring, tmp_path):
    feed(ring, 20)
    p = ring.protect(100.0, 135.0, tmp_path / "keep")
    assert p.missing and "before the oldest segment" in p.missing[0]
    assert p.taken == [15, 16, 17]   # 130..136: the part still in the ring


def test_gaps_and_snapshot(ring):
    feed(ring, 3)
    ring.add_gap(106.0, 109.5, "ffmpeg restarted (run 2)")
    snap = ring.snapshot()
    assert snap["segments"] == 3 and snap["gaps"][0]["reason"].startswith("ffmpeg restarted")
    assert snap["bytes_completed"] > 0


def test_existing_file_in_destination_is_never_overwritten(ring, tmp_path):
    feed(ring, 2)
    dest = tmp_path / "keep"
    dest.mkdir()
    (dest / "seg_000000000.ts").write_bytes(b"older match")
    ring.protect(100.0, 101.0, dest)
    assert (dest / "seg_000000000.ts").read_bytes() == b"older match"
    assert (dest / "seg_000000000_r0.ts").exists()
