"""Add github to the skill source enum

Autogenerate does not compare enum members, so this revision is written by hand.
SQLite stores the enum as VARCHAR(6) with no CHECK constraint, so "GITHUB" needs no
DDL (and a batch table copy would break `alembic upgrade --sql`). The revision marks
the change and, on downgrade, turns skills confirmed from GitHub into manual ones.

Revision ID: 5cf38b648d5f
Revises: 32b85dc5a0ea
Create Date: 2026-12-04 14:43:11.004668

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5cf38b648d5f"
down_revision: str | Sequence[str] | None = "32b85dc5a0ea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema: nothing to change on SQLite (see the module docstring)."""


def downgrade() -> None:
    """Downgrade schema: skills confirmed from GitHub become manual ones."""
    op.execute("UPDATE profileskill SET source = 'MANUAL' WHERE source = 'GITHUB'")
