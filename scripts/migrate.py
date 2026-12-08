"""Migrate the local database to the latest revision: `uv run python scripts/migrate.py`.

A database stamped with a revision this checkout does not have (it was migrated on another
branch) cannot be upgraded; the script says so in one line and names `make seed` as the fix.
"""

import sys
from pathlib import Path

# `app` is not an installed package, and a script's own folder is what lands on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from alembic.runtime.migration import MigrationContext  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import NullPool  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import ALEMBIC_INI  # noqa: E402


def head_revision() -> str | None:
    return ScriptDirectory.from_config(Config(ALEMBIC_INI)).get_current_head()


def unknown_revisions(database_url: str) -> list[str]:
    """The revisions stamped on the database that no migration file here defines."""
    scripts = ScriptDirectory.from_config(Config(ALEMBIC_INI))
    known = {script.revision for script in scripts.walk_revisions()}
    engine = create_engine(database_url, poolclass=NullPool)
    with engine.connect() as connection:
        stamped = MigrationContext.configure(connection).get_current_heads()
    return [revision for revision in stamped if revision not in known]


def main() -> int:
    unknown = unknown_revisions(Settings().database_url)
    if unknown:
        print(
            f"The database is at revision {', '.join(unknown)}, which this checkout does not"
            " have (migrated on another branch?): run `make seed` to reset it to the demo data.",
            file=sys.stderr,
        )
        return 1
    command.upgrade(Config(ALEMBIC_INI), "head")
    print("The database is at the latest revision.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
