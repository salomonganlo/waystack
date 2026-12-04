"""The SQLite engine, brought up to the latest schema by the Alembic migrations."""

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine
from sqlmodel import create_engine

from app.config import PROJECT_ROOT

ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"


def migrate_to_head(engine: Engine) -> None:
    """Apply every migration the database lacks, on one connection and transaction."""
    config = Config(ALEMBIC_INI)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


def create_db_engine(database_url: str) -> Engine:
    """Create the engine and migrate its database to the latest revision (D11)."""
    engine = create_engine(database_url, connect_args={"check_same_thread": False})
    migrate_to_head(engine)
    return engine
