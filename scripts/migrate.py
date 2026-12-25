"""Migrate the local database to the latest revision: `uv run python scripts/migrate.py`.

A database stamped with a revision this checkout does not have (it was migrated on another
branch) cannot be upgraded; the script says so in one line, with the command that resets it.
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
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import ALEMBIC_INI, DatabaseUnavailable  # noqa: E402
from app.seed import is_developers_own, reset_refusal  # noqa: E402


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


def reset_command(database_url: str) -> str | None:
    """The command that resets this database to the demo data; None when none may."""
    if is_developers_own(database_url):
        return "make seed"
    if reset_refusal(make_url(database_url)):
        return None
    return "uv run python scripts/seed_demo.py --yes --configured-database"


def main() -> int:
    database_url = Settings().database_url
    try:
        unknown = unknown_revisions(database_url)
    except OperationalError:
        if make_url(database_url).get_backend_name() != "postgresql":
            raise
        print(DatabaseUnavailable(), file=sys.stderr)
        return 1
    if unknown:
        reset = reset_command(database_url)
        fix = (
            f"run `{reset}` to reset it to the demo data"
            if reset
            else "use the checkout that has it"
        )
        print(
            f"The database is at revision {', '.join(unknown)}, which this checkout does not"
            f" have (migrated on another branch?): {fix}.",
            file=sys.stderr,
        )
        return 1
    command.upgrade(Config(ALEMBIC_INI), "head")
    print("The database is at the latest revision.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
