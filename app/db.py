"""The database engine, SQLite or Postgres, brought up to the latest schema by the Alembic
migrations, and the statements the two databases need written for them."""

import math
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import URL, Engine
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import make_url
from sqlmodel import Session, SQLModel, create_engine

from app.config import PROJECT_ROOT

ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"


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


def create_db_engine(database_url: str, busy_timeout_seconds: float) -> Engine:
    """Create the engine and migrate its database to the latest revision (D11).

    A write that finds its rows (Postgres) or the database (SQLite) locked by another waits
    up to `busy_timeout_seconds` for it, instead of failing at once (D15). A pooled
    connection is checked before use, so a restart of the database server costs no request.
    """
    engine = create_engine(
        database_url,
        connect_args=connect_args(database_url, busy_timeout_seconds),
        pool_pre_ping=True,
    )
    migrate_to_head(engine)
    return engine


def insert_into(session: Session, table: type[SQLModel]) -> postgresql.Insert | sqlite.Insert:
    """An INSERT with `on_conflict_do_nothing` and `on_conflict_do_update`: the same clause on
    both databases, but SQLAlchemy has one construct for each."""
    if session.get_bind().dialect.name == "postgresql":
        return postgresql.insert(table)
    return sqlite.insert(table)
