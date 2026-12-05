"""SQL built from strings is a lint error in `app/` (#22): ruff's S608 stays on."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

INTERPOLATED_SQL = """
def find(name: str) -> str:
    return f"SELECT * FROM developer WHERE display_name = '{name}'"
"""

BOUND_SQL = """
from sqlalchemy import text

FIND = text("SELECT * FROM developer WHERE display_name = :name")
"""


def lint(source: str, filename: str) -> subprocess.CompletedProcess[str]:
    """Lint `source` as if it were `filename`, with the project's own ruff settings."""
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--stdin-filename",
            filename,
            "--output-format",
            "concise",
            "-",
        ],
        input=source,
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )


def test_ruff_flags_sql_built_with_an_f_string_in_app() -> None:
    result = lint(INTERPOLATED_SQL, "app/query.py")

    assert result.returncode == 1
    assert "S608" in result.stdout


def test_ruff_accepts_a_text_query_with_a_bound_parameter_in_app() -> None:
    result = lint(BOUND_SQL, "app/query.py")

    assert "S608" not in result.stdout
