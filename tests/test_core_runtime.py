"""core/paths, core/priority, core/game, core/ffmpeg: offline, no game, no GPU."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from valcoach.core import ffmpeg as ffm
from valcoach.core import game, paths, priority


# -- paths (R8) ----------------------------------------------------------------------------------
def test_paths_live_under_the_app_root(app_home):
    assert paths.root() == app_home
    for d in (paths.bin_dir(), paths.buffer_dir(), paths.matches_dir(), paths.logs_dir(), paths.cache_dir()):
        assert d.is_dir() and app_home in d.parents
    assert paths.match_dir("20261205-120000") == app_home / "matches" / "20261205-120000"


def test_paths_default_to_localappdata(monkeypatch, tmp_path):
    monkeypatch.delenv("VALCOACH_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert paths.root() == tmp_path / "ValCoach"
    assert paths.buffer_dir(create=False) == tmp_path / "ValCoach" / "buffer"


# -- priority (R3) -------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows priority classes")
def test_subprocess_flags_are_below_normal_with_no_window():
    flags = priority.popen_flags()
    assert flags & subprocess.BELOW_NORMAL_PRIORITY_CLASS
    assert flags & subprocess.CREATE_NO_WINDOW
    assert priority.popen_flags(new_group=True) & subprocess.CREATE_NEW_PROCESS_GROUP


def test_ffmpeg_filter_graphs_are_single_threaded():
    assert priority.FFMPEG_GLOBAL_THREAD_ARGS == ["-filter_threads", "1", "-filter_complex_threads", "1"]


def test_cap_threads_sets_library_limits(monkeypatch):
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        monkeypatch.delenv(var, raising=False)
    priority.cap_threads(2)
    import os

    assert os.environ["OMP_NUM_THREADS"] == "2" and os.environ["OPENBLAS_NUM_THREADS"] == "2"


# -- game detection (R1) -------------------------------------------------------------------------
def test_is_running_matches_the_exe_name_case_insensitively():
    assert game.is_running(["explorer.exe", "valorant-win64-shipping.EXE"])
    assert not game.is_running(["explorer.exe", "VALORANT.exe", "RiotClientServices.exe"])
    assert game.is_running(lambda: ["VALORANT-Win64-Shipping.exe"])


@pytest.mark.skipif(sys.platform != "win32", reason="toolhelp snapshot is Windows-only")
def test_process_snapshot_lists_this_python():
    names = [n.lower() for n in game.process_names()]
    assert any(n.startswith("python") for n in names)


def test_game_detection_never_opens_a_process_handle():
    src = Path(game.__file__).read_text(encoding="utf-8")
    code = src.split('"""', 2)[2]  # skip the module docstring, which explains the rule
    for forbidden in ("OpenProcess", "ReadProcessMemory", "psutil", "pywin32", "win32api"):
        assert forbidden not in code


# -- ffmpeg resolution (R7) ----------------------------------------------------------------------
def _fake_exe(path: Path, payload: bytes = b"ffmpeg") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def test_configured_and_env_paths_win(monkeypatch, tmp_path):
    a = _fake_exe(tmp_path / "a" / f"ffmpeg{ffm.EXE}")
    b = _fake_exe(tmp_path / "b" / f"ffmpeg{ffm.EXE}")
    _fake_exe(tmp_path / "b" / f"ffprobe{ffm.EXE}")
    monkeypatch.setenv("VALCOACH_FFMPEG", str(b))
    assert ffm.resolve(str(a)) == ffm.FFmpeg(a, None, "configured")
    found = ffm.resolve()
    assert found.ffmpeg == b and found.ffprobe == b.with_name(f"ffprobe{ffm.EXE}") and found.source == "env"
    with pytest.raises(ffm.FFmpegMissing):
        ffm.resolve(str(tmp_path / "missing.exe"))


def test_frozen_build_extracts_bundled_ffmpeg_once_and_checks_the_hash(monkeypatch, tmp_path, app_home):
    bundle = tmp_path / "_MEI1234"
    src = _fake_exe(bundle / "ffmpeg" / f"ffmpeg{ffm.EXE}", b"v1-binary")
    _fake_exe(bundle / "ffmpeg" / f"ffprobe{ffm.EXE}", b"probe")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    first = ffm.resolve()
    dest = app_home / "bin" / f"ffmpeg{ffm.EXE}"
    assert first.source == "bundled" and first.ffmpeg == dest and dest.read_bytes() == b"v1-binary"
    assert first.ffprobe == dest.with_name(f"ffprobe{ffm.EXE}")

    stamp = dest.stat().st_mtime_ns
    ffm.resolve()
    assert dest.stat().st_mtime_ns == stamp  # identical: not copied again

    src.write_bytes(b"v2-binary!")  # a new exe version bundles a different ffmpeg
    ffm.resolve()
    assert dest.read_bytes() == b"v2-binary!"
    assert not list(dest.parent.glob("*.part"))


def test_previously_extracted_copy_is_used_from_source(monkeypatch, app_home):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    dest = _fake_exe(app_home / "bin" / f"ffmpeg{ffm.EXE}")
    assert ffm.resolve() == ffm.FFmpeg(dest, None, "extracted")


def test_missing_ffmpeg_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(ffm.shutil, "which", lambda _: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with pytest.raises(ffm.FFmpegMissing):
        ffm.resolve()
