"""The API description that the website's client is generated from (#298)."""

import json
from pathlib import Path

import pytest

from tests.scratch_repo import load_script

export = load_script("export_openapi")


def test_the_committed_description_is_up_to_date() -> None:
    assert export.main(["--check"]) == 0, "run `make openapi` and commit frontend/openapi.json"


def test_an_old_or_missing_description_fails_the_check_and_says_what_to_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = tmp_path / "openapi.json"
    assert export.main(["--check"], document) == 1

    export.main([], document)
    assert export.main(["--check"], document) == 0
    changed = json.loads(document.read_text(encoding="utf-8"))
    del changed["paths"]["/api/v1/header"]
    document.write_text(json.dumps(changed), encoding="utf-8")

    assert export.main(["--check"], document) == 1
    assert "export_openapi.py" in capsys.readouterr().err


def test_it_describes_the_json_api_and_not_the_pages() -> None:
    paths = json.loads(export.current())["paths"]

    assert "/api/v1/session/developer" in paths  # local mode's routes too
    assert all(path.startswith("/api/v1/") for path in paths)
