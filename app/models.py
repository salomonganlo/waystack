"""Persistence: SQLModel tables."""

from sqlmodel import Field, SQLModel


class Developer(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    display_name: str
    email: str = Field(unique=True, index=True)


# Every table above is registered here; the engine creates them all on startup.
metadata = SQLModel.metadata
