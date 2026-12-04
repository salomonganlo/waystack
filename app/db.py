"""The SQLite engine and the per-request database session."""

from sqlalchemy import Engine
from sqlmodel import create_engine

from app.models import metadata


def create_db_engine(database_url: str) -> Engine:
    """Create the engine and every table that does not exist yet."""
    engine = create_engine(database_url, connect_args={"check_same_thread": False})
    metadata.create_all(engine)
    return engine
