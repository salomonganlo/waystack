"""Create the roadmap follow-up table

Revision ID: 6ee07248b7d5
Revises: 9b2b1da724f7
Create Date: 2026-12-04 16:58:41.197912

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6ee07248b7d5"
down_revision: str | Sequence[str] | None = "9b2b1da724f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "roadmap_follow_up",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("question", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column("answer", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmap.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id", "position"),
    )
    with op.batch_alter_table("roadmap_follow_up", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_roadmap_follow_up_roadmap_id"), ["roadmap_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("roadmap_follow_up", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_roadmap_follow_up_roadmap_id"))
    op.drop_table("roadmap_follow_up")
