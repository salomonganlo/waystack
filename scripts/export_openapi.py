#!/usr/bin/env python3
"""Write the JSON API's OpenAPI document that the website's client is generated from.

    uv run python scripts/export_openapi.py           # after a change to app/api/v1/
    uv run python scripts/export_openapi.py --check   # fail when the committed one is old (CI)

Only the JSON API is in it, not the pages. It reads no setting and opens no database.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # `app` is not an installed package

from fastapi import FastAPI  # noqa: E402

from app.api.v1 import install_api  # noqa: E402

DOCUMENT = ROOT / "frontend" / "openapi.json"


def current() -> str:
    """The document of the API as the code has it now."""
    app = FastAPI(title="Waystack")
    install_api(app, picker=True)
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str], document: Path = DOCUMENT) -> int:
    wanted = current()
    if "--check" not in argv:
        document.write_text(wanted, encoding="utf-8")
        return 0
    if document.is_file() and document.read_text(encoding="utf-8") == wanted:
        return 0
    print(
        "The website's API description is out of date:"
        " run `uv run python scripts/export_openapi.py` and commit frontend/openapi.json.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
