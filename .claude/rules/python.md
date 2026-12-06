---
paths:
  - "**/*.py"
  - "pyproject.toml"
---

# Idiomatic Python (scored by judges)

- Python 3.12+, managed with **uv** (`pyproject.toml`, `uv.lock`). No `requirements.txt`, no `setup.py`.
- Type hints everywhere; `pyright` strict on `app/`. Prefer `X | None`, `list[str]`, `collections.abc` types.
- Pydantic v2 models for I/O; SQLModel tables for persistence. Settings via `pydantic-settings` (`app/config.py`).
- FastAPI: `async def` route handlers only when they await something, else `def` (see `async-db.md`); dependencies via `Depends`/`Annotated`, routers per feature in `app/api/`, typed response models, `HTTPException` for client errors.
- Small pure functions for domain logic (`app/domain/`), no framework imports there. Dataclasses or Pydantic for value objects; `enum.StrEnum` for fixed sets.
- Pythonic, not Java/TS-flavoured: no getters/setters, no manager/factory class zoo, no `I`-prefixed interfaces; use `Protocol` only where a seam is needed. Comprehensions, context managers, `pathlib`, f-strings, `logging` (never `print` in app code).
- Errors: raise specific exceptions; never bare `except:`; never swallow errors silently.
- Tests: `pytest` + `httpx.AsyncClient`/`TestClient`, fixtures in `conftest.py`, `@pytest.mark.parametrize` over copy-paste. Markers: `wip`, `slow`.
- ruff (format + lint) and pyright run automatically after every edit; fix what they report before moving on.
