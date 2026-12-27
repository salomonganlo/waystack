"""Node and TypeScript files live in frontend/ only (ADR 0003, #256)."""

from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import git, init_repo, load_script

check = load_script("check_node_files")


@pytest.mark.parametrize(
    "path",
    [
        "package.json",
        "app/package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "scripts/tool.ts",
        "app/view.tsx",
        "app/templates/page.js",
        "app/static/js/page.ts",
        "app/static/js/lib/page.js",
        "frontend-old/main.ts",
        "frontend/node_modules/x/index.js",
    ],
)
@pytest.mark.parametrize("staged", [True, False], ids=["staged", "untracked"])
def test_a_node_file_elsewhere_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], path: str, staged: bool
) -> None:
    repo = init_repo(tmp_path / "repo")
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text("")
    if staged:
        git(repo, "add", ".")

    assert check.main(repo) == 1
    assert path in capsys.readouterr().err


@pytest.mark.parametrize(
    "path",
    ["frontend/package.json", "frontend/src/main.tsx", "app/static/js/page.js", "app/main.py"],
)
def test_the_frontend_and_the_page_scripts_are_allowed(path: str) -> None:
    assert not check.misplaced(path)


def test_the_project_has_no_misplaced_node_file() -> None:
    assert check.main() == 0


@pytest.mark.parametrize(
    "folder",
    ["node_modules", "dist", "build", "src/api/generated", "test-results", "playwright-report"],
)
def test_installed_and_built_frontend_files_are_ignored(folder: str) -> None:
    ignored = git(PROJECT_ROOT, "check-ignore", f"frontend/{folder}/x.js")

    assert ignored == f"frontend/{folder}/x.js"
