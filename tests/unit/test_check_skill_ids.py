"""The skill graph can change, but no ID disappears or names another skill (#256)."""

import json
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import commit, git, init_repo, load_script

check = load_script("check_skill_ids")

SQL = {"id": 1, "name": "SQL", "parent_id": None}
JAVASCRIPT = {"id": 2, "name": "JavaScript", "parent_id": None}
REACT = {"id": 3, "name": "React", "parent_id": 2}


def write(repo: Path, *skills: dict[str, object]) -> None:
    (repo / "skills.json").write_text(json.dumps(skills), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """On `topic`, cut from a `develop` whose skill graph has two skills."""
    repo = init_repo(tmp_path / "repo")
    git(repo, "switch", "-q", "-c", "develop")
    write(repo, SQL, JAVASCRIPT)
    git(repo, "add", ".")
    commit(repo, "Skill graph")
    git(repo, "switch", "-q", "-c", "topic")
    return repo


def run(repo: Path, base: str = "develop") -> int:
    return check.main(["--base", base], root=repo)


def test_new_skills_and_new_parents_are_fine(repo: Path) -> None:
    write(repo, REACT, {**SQL, "parent_id": 2}, {**JAVASCRIPT, "name": " javascript"})

    assert run(repo) == 0


@pytest.mark.parametrize(
    ("skills", "problem"),
    [
        ([SQL], "ID 2 (JavaScript) disappeared"),
        ([SQL, {**JAVASCRIPT, "name": "Rust"}], "ID 2 was JavaScript, now Rust"),
        ([SQL, JAVASCRIPT, {**REACT, "id": 2}], "ID 2 is listed twice"),
    ],
    ids=["removed", "reused", "duplicate"],
)
def test_an_id_that_loses_its_skill_fails(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    skills: list[dict[str, object]],
    problem: str,
) -> None:
    write(repo, *skills)

    assert run(repo) == 1
    assert problem in capsys.readouterr().err


def test_a_committed_change_is_compared_with_the_base_branch(repo: Path) -> None:
    write(repo, SQL)
    git(repo, "add", ".")
    commit(repo, "Drop a skill")

    assert run(repo) == 1


def test_a_skill_added_on_the_base_after_the_branch_was_cut_is_not_missing(repo: Path) -> None:
    git(repo, "switch", "-q", "develop")
    write(repo, SQL, JAVASCRIPT, REACT)
    git(repo, "add", ".")
    commit(repo, "Add React")
    git(repo, "switch", "-q", "topic")

    assert run(repo) == 0


def test_a_base_that_cannot_be_read_fails(repo: Path) -> None:
    assert run(repo, "no-such-branch") == 1


def test_ci_compares_with_the_target_branch_or_the_commit_before_the_push() -> None:
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert 'python3 scripts/check_skill_ids.py --base "$BASE"' in workflow
    assert "github.base_ref" in workflow
    assert "github.event.before" in workflow
