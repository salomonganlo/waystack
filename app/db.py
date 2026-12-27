"""The database engine, SQLite or Postgres, brought up to the latest schema by the Alembic
migrations, and the statements the two databases need written for them."""

import math
from typing import Any

import psycopg
from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Engine, ExceptionContext, event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, create_engine

from app.config import PROJECT_ROOT, Settings

ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"
LOCAL_POSTGRES_PORT = 54329  # compose.postgres.yaml
SQLITE_FILE = PROJECT_ROOT / "waystack-dev.db"
"""The developer's database before Postgres became the default (ADR 0004)."""

USE_SQLITE = (
    f"To use a SQLite file instead, which works for one more release, set"
    f" DATABASE_URL=sqlite:///{SQLITE_FILE.name} in your env file."
)
START_POSTGRES = (
    "Postgres did not answer, or another program holds its tables: start it with `make db`, stop"
    " any other app on this database, and check DATABASE_URL."
)


class DatabaseUnavailable(RuntimeError):
    """The Postgres server cannot be used; the message says what to do."""

    def __init__(self) -> None:
        super().__init__(f"{START_POSTGRES} {USE_SQLITE}")


def earlier_file_notice(settings: Settings) -> str | None:
    """What to tell a developer whose earlier SQLite data the new default would seem to lose."""
    if "database_url" in settings.model_fields_set or not SQLITE_FILE.exists():
        return None
    return (
        f"Waystack now keeps its data in Postgres. Your earlier data is still in"
        f" {SQLITE_FILE.name}, untouched, but is not shown. {USE_SQLITE}"
        " `make dev` keeps its data then; only `make seed` resets it."
    )


def migrate_to_head(engine: Engine) -> None:
    """Apply every migration the database lacks, on one connection and transaction."""
    config = Config(ALEMBIC_INI)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def connect_args(database_url: str, busy_timeout_seconds: float) -> dict[str, Any]:
    """The driver's own settings: how long a write waits for another's lock before it fails,
    and on Postgres the UTC clock SQLite has."""
    match make_url(database_url).get_backend_name():
        case "sqlite":
            return {"check_same_thread": False, "timeout": busy_timeout_seconds}
        case "postgresql":
            wait = max(1, math.ceil(busy_timeout_seconds * 1000))  # 0 would mean "for ever"
            return {"options": f"-c lock_timeout={wait} -c timezone=UTC"}
        case other:
            raise ValueError(f"DATABASE_URL must name a SQLite or Postgres database, not {other}")


THIS_MACHINE = frozenset({"127.0.0.1", "localhost", "::1"})


def not_plainly_local(url: URL) -> str | None:
    """Why a Postgres `url` cannot be trusted to open the database it names, on this machine;
    None when it can. In a query string, `?dbname=` and `?host=` win over the address."""
    if url.query:
        return "its address has a query string, which can name another database"
    if url.host not in THIS_MACHINE:
        return "its server is not this machine"
    return None


def new_engine(database_url: str | URL, **options: Any) -> Engine:
    """The one place that makes an engine: its errors end up in logs, so they never hold a value
    of a statement (a goal, an email, who someone is)."""
    engine = create_engine(database_url, hide_parameters=True, **options)
    event.listen(engine, "handle_error", _leave_out_values)
    return engine


def _leave_out_values(context: ExceptionContext) -> None:
    """Postgres repeats values in its own message, which `hide_parameters` does not reach: in the
    lines after the first (`DETAIL: Key (email)=(...) already exists`), and in the first one too
    for a value of the wrong kind (SQLSTATE class 22). SQLite names only tables and columns."""
    error, wrapper = context.original_exception, context.sqlalchemy_exception
    if not isinstance(error, psycopg.Error) or error.diag.message_primary is None:
        return  # not an answer of the server
    said, state = str(error), error.sqlstate or ""
    kept = "a value was refused" if state.startswith("22") else error.diag.message_primary
    kept = f"{kept} (SQLSTATE {state})"
    error.args = (kept,)
    if wrapper is not None:
        wrapper.args = (str(wrapper.args[0]).replace(said, kept), *wrapper.args[1:])


def create_db_engine(
    database_url: str, busy_timeout_seconds: float, *, migrate: bool = True
) -> Engine:
    """Create the engine and migrate its database to the latest revision (D11), unless another
    process of the same release does.

    A write that finds its rows (Postgres) or the database (SQLite) locked by another waits
    up to `busy_timeout_seconds` for it, instead of failing at once (D15). A pooled
    connection is checked before use, so once a restarted server is back, no request fails on
    a connection from before.
    """
    engine = new_engine(
        database_url,
        connect_args=connect_args(database_url, busy_timeout_seconds),
        pool_pre_ping=True,
    )
    try:
        if migrate:
            migrate_to_head(engine)
    except OperationalError as error:
        engine.dispose()
        if engine.dialect.name != "postgresql":
            raise
        raise DatabaseUnavailable from error
    if engine.dialect.name == "sqlite":
        # Only now: a migration copies tables, and dropping the old copy would empty the others.
        event.listen(engine, "connect", _enforce_foreign_keys)
        engine.dispose()  # the connection that migrated goes; the next ones enforce
    return engine


def _enforce_foreign_keys(connection: DBAPIConnection, _record: object) -> None:
    """SQLite checks them only when asked, on each connection. Without them, a request that
    waited for the AI while its developer was deleted would store rows of nobody (#262).

    Known gap, on SQLite only: it gives the highest deleted ID out again, so such a request
    could still write to a new profile made in the meantime (D61)."""
    connection.cursor().execute("PRAGMA foreign_keys=ON")


def insert_into(session: Session, table: type[SQLModel]) -> postgresql.Insert | sqlite.Insert:
    """An INSERT with `on_conflict_do_nothing` and `on_conflict_do_update`: the same clause on
    both databases, but SQLAlchemy has one construct for each."""
    if session.get_bind().dialect.name == "postgresql":
        return postgresql.insert(table)
    return sqlite.insert(table)
