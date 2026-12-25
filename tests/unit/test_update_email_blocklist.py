"""The temporary-email list is replaced only by a file that passes every check (#260)."""

import hashlib
from pathlib import Path

import pytest

from app.domain.email_domains import BLOCKLIST_PATH
from tests.scratch_repo import load_script

update = load_script("update_email_blocklist")

CURRENT = [f"temp{number:03}.example" for number in range(100)]


def text(domains: list[str]) -> str:
    return "".join(f"{domain}\n" for domain in domains)


@pytest.fixture
def blocklist(tmp_path: Path) -> Path:
    path = tmp_path / "blocklist.conf"
    path.write_text(text(CURRENT))
    return path


@pytest.fixture
def download(tmp_path: Path) -> Path:
    return tmp_path / "download.conf"


def test_a_good_file_replaces_the_list(
    blocklist: Path, download: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    download.write_text(text([*CURRENT, "temp100.example"]))

    assert update.main([str(download)], blocklist) == 0

    assert blocklist.read_bytes() == download.read_bytes()
    assert sorted(path.name for path in blocklist.parent.iterdir()) == [
        "blocklist.conf",
        "download.conf",
    ]
    out = capsys.readouterr().out
    assert "101 domains" in out  # the figures the note beside the list needs
    assert hashlib.sha256(download.read_bytes()).hexdigest() in out


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (text([*CURRENT, "Temp100.example"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "nodot"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "temp-.example"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "u..example"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "192.0.2.1"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, f"{'x' * 64}.example"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "dev@example.com"]), "line 101: not a lower-case ASCII domain"),
        (text([*CURRENT, "temp100.example "]), "line 101: not a lower-case ASCII domain"),
        (text(["# comment", *CURRENT]), "line 1: not a lower-case ASCII domain"),
        (text([*CURRENT, ""]), "line 101: not a lower-case ASCII domain"),
        (text(CURRENT).replace("\n", "\r\n"), "line 1: not a lower-case ASCII domain"),
        (text(CURRENT).rstrip("\n"), "does not end with a line break"),
        (text([*CURRENT, "t\N{LATIN SMALL LETTER E WITH ACUTE}mp.example"]), "not ASCII"),
        (text([*CURRENT, CURRENT[-1]]), "line 101: repeated"),
        (text([*CURRENT, "aaa.example"]), "line 101: out of order"),
        (text(CURRENT[:79]), "79 domains, now 100"),
        (text([*CURRENT, *(f"u{n:03}.example" for n in range(51))]), "151 domains, now 100"),
        ("", "0 domains, now 100"),
        (text(["gmail.com", *CURRENT]), "gmail.com would refuse the everyday provider gmail.com"),
        (text(["co.uk", *CURRENT]), "co.uk would refuse the everyday provider yahoo.co.uk"),
    ],
)
def test_a_bad_file_is_refused_and_the_list_stays(
    blocklist: Path,
    download: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    problem: str,
) -> None:
    download.write_text(content, encoding="utf-8", newline="")

    assert update.main([str(download)], blocklist) == 1

    assert problem in capsys.readouterr().err
    assert blocklist.read_text() == text(CURRENT)


def test_a_missing_file_is_refused(blocklist: Path, download: Path) -> None:
    assert update.main([str(download)], blocklist) == 1
    assert blocklist.read_text() == text(CURRENT)


def test_the_committed_list_passes_the_checks() -> None:
    committed = BLOCKLIST_PATH.read_bytes()
    assert update.problems(committed, committed) == []


def test_the_note_beside_the_list_describes_the_committed_file() -> None:
    committed = BLOCKLIST_PATH.read_bytes()
    note = BLOCKLIST_PATH.with_suffix(".md").read_text(encoding="utf-8")
    assert hashlib.sha256(committed).hexdigest() in note
    assert f"**Domains:** {len(committed.splitlines())}\n" in note
