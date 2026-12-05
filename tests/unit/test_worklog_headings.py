"""A merged `### D10 + D12.` heading stays resolvable for all three worklog scripts."""

import subprocess
import sys
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import commit, init_repo, load_script

MERGED = (
    "## Decisions\n### D10 + D12. Merged\n- **Commits:** old\n### D11. Other\n- **Commits:** x\n"
)


@pytest.mark.parametrize("trailer", ["D10", "D11", "D12"])
def test_the_commit_msg_hook_accepts_every_id_a_merged_heading_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trailer: str
) -> None:
    repo = init_repo(tmp_path / "repo")
    (repo / ".worklog").mkdir()
    (repo / ".worklog" / "README.md").write_text(MERGED, encoding="utf-8")
    message = tmp_path / "msg"
    message.write_text(f"Carry it out\n\nDecision: {trailer}\n", encoding="utf-8")
    script = load_script("validate_decision_trailer")
    monkeypatch.setattr(script, "ROOT", repo)

    assert script.main(str(message)) == 0


def test_check_and_sync_read_a_merged_heading_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo(tmp_path / "repo")
    commit(repo, "Pick Tailwind\n\nDecision: D12")
    check = load_script("check_submission")
    sync = load_script("sync_decision_commits")
    monkeypatch.setattr(sync, "ROOT", repo)

    assert check.decision_ids(MERGED) == [10, 12, 11]
    assert sync.synced(MERGED).count("`") == 2  # D12's commit lands on the merged entry


def test_the_commit_msg_script_exits_zero_from_the_command_line(tmp_path: Path) -> None:
    message = tmp_path / "msg"
    message.write_text("Tidy\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, PROJECT_ROOT / "scripts" / "validate_decision_trailer.py", message],
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0
