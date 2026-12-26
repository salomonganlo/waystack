"""Alembic environment: runs the revisions in `versions/` against the app's database.

The app passes its own connection in `config.attributes["connection"]` (see `app.db`);
the `alembic` CLI connects to `Settings().database_url` instead.
`render_as_batch=True` makes autogenerate write batch operations, so column changes
work on SQLite (D10).
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, NullPool
from sqlmodel import SQLModel

import app.models  # noqa: F401  (registers every table on SQLModel.metadata)
from app.config import Settings
from app.db import new_engine

config = context.config
target_metadata = SQLModel.metadata

# Only the CLI sets up logging: the app keeps its own logging configuration.
if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def run_migrations_offline() -> None:
    """Write the SQL to stdout instead of running it (`alembic upgrade head --sql`)."""
    context.configure(
        url=Settings().database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _begin_on_sqlite(connection: Connection) -> None:
    """Begin the transaction that Python's sqlite3 would start only at the first data change:
    each `ALTER TABLE` before it would stay when a later step fails, and no retry could pass.
    IMMEDIATE: a second process waits here, then reads the revision the first one left."""
    if connection.dialect.name != "sqlite":
        return
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _run_migrations(connection: Connection) -> None:
    """Run every step in the caller's one transaction: all of them stay, or none."""
    _begin_on_sqlite(connection)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run the migrations on the app's connection, or on a new one from `Settings`."""
    connection: Connection | None = config.attributes.get("connection")
    if connection is not None:
        _run_migrations(connection)
        return
    engine = new_engine(Settings().database_url, poolclass=NullPool)
    with engine.begin() as connection:
        _run_migrations(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
