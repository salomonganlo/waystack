"""Session start stays within its hook timeout: no leak scan, and a bounded log catch-up (#255)."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import load_script

HOOKS = PROJECT_ROOT / ".claude" / "hooks"


@pytest.fixture
def exporter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The export hook on a scratch project with two ended sessions to catch up on."""
    spec = importlib.util.spec_from_file_location("export_log", HOOKS / "export_session_log.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    raw = tmp_path / "raw"
    raw.mkdir()
    for n in (1, 2):
        transcript = raw / f"session-{n}.jsonl"
        transcript.write_text(f'{{"timestamp": "2026-01-0{n}T10:00:00Z", "text": "hi"}}\n')
        os.utime(transcript, (n, n))
    monkeypatch.setattr(module, "OUT", tmp_path / "agent-logs")
    monkeypatch.setattr(module, "STATE", tmp_path / "tmp" / "exported.json")
    monkeypatch.setattr(module, "_project_log_dir", lambda: raw)
    return module


def exported(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "agent-logs").glob("*.jsonl"))


def test_a_catch_up_out_of_time_goes_on_at_the_next_session(
    exporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exporter, "CATCH_UP_SECONDS", 0)
    monkeypatch.setattr("sys.argv", ["export", "--catch-up", "--quiet"])

    exporter.main()
    assert exported(tmp_path) == ["2026-01-01-1.jsonl"]

    exporter.main()
    assert exported(tmp_path) == ["2026-01-01-1.jsonl", "2026-01-02-1.jsonl"]


def test_a_manual_export_is_never_cut_short(
    exporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(exporter, "CATCH_UP_SECONDS", 0)
    monkeypatch.setattr("sys.argv", ["export", "--all", "--quiet"])

    exporter.main()

    assert exported(tmp_path) == ["2026-01-01-1.jsonl", "2026-01-02-1.jsonl"]


def test_an_export_that_is_killed_keeps_the_sessions_already_done(
    exporter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = exporter.export

    def killed_on_the_second(transcript: Path, *args: object, **kwargs: object) -> object:
        if transcript.stem == "session-2":
            raise KeyboardInterrupt
        return export(transcript, *args, **kwargs)

    monkeypatch.setattr(exporter, "export", killed_on_the_second)
    monkeypatch.setattr("sys.argv", ["export", "--catch-up", "--quiet"])

    with pytest.raises(KeyboardInterrupt):
        exporter.main()

    assert list(json.loads(exporter.STATE.read_text())) == ["session-1"]


def test_the_catch_up_leaves_room_in_the_hook_timeout(exporter: ModuleType) -> None:
    settings = json.loads((PROJECT_ROOT / ".claude" / "settings.json").read_text())
    (hook,) = settings["hooks"]["SessionStart"][0]["hooks"]

    assert hook["timeout"] / 2 >= exporter.CATCH_UP_SECONDS


def test_the_session_start_message_recalls_the_rules_and_scans_nothing(tmp_path: Path) -> None:
    (tmp_path / ".claude" / "hooks").mkdir(parents=True)  # no export script: nothing is exported

    done = subprocess.run(
        [HOOKS / "session_start.sh"],
        input="{}",
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0
    assert "/decision" in done.stdout
    assert done.stderr == ""


def test_the_session_status_does_not_scan_for_leaks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    check = load_script("check_submission")
    monkeypatch.setattr(check, "check_leaks", lambda: pytest.fail("the scan ran"))

    assert check.main(["--brief"]) == 0
    assert "scripts/check_leaks.py" in capsys.readouterr().out
