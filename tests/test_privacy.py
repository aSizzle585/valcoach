"""Privacy guard: nothing that is (or is about to be) committed may leak images,
recordings, Riot IDs, player names, or account/match ids. Same check as the pre-commit hook."""

import string
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import privacy_check as pc  # noqa: E402

# Built at runtime so this file doesn't itself contain an id-shaped string.
FAKE_UUID = "-".join(["1a2b3c4d", "0000", "4abc", "8def", "0123456789ab"]).encode()
FAKE_PUUID78 = (string.ascii_letters + string.digits + "-_")[::-1].ljust(78, "x").encode()


def test_repository_has_no_private_data():
    problems, n_files, _ = pc.check(staged=False)
    assert n_files > 0
    assert problems == []


def test_images_only_allowed_in_masked_fixtures():
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
    assert pc.scan_bytes("tests/fixtures/masked/x/frame.png", png, []) == []
    assert pc.scan_bytes("docs/screenshot.png", png, [])
    assert pc.scan_bytes("notes/renamed.txt", png, [])  # caught by signature, not extension
    assert pc.scan_bytes("tests/fixtures/masked/x/clip.mp4", b"\0" * 32, [])  # video never allowed


def test_id_shaped_strings_are_caught():
    assert pc.scan_bytes("a.json", b'{"subject": "' + FAKE_UUID + b'"}', [])
    assert pc.scan_bytes("a.txt", b"puuid=" + FAKE_PUUID78, [])
    assert pc.scan_bytes("a.py", b"# " + b"-" * 78, []) == []  # comment dividers are fine


def test_denylisted_names_are_caught_case_insensitively_without_printing_them():
    deny = [(b"somebodyname", "player name")]
    problems = pc.scan_bytes("a.md", b"killed by SomebodyName", deny)
    assert len(problems) == 1 and "player name" in problems[0] and "SomebodyName" not in problems[0]
