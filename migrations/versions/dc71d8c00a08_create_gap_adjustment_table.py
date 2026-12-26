"""Create gap adjustment table

Revision ID: dc71d8c00a08
Revises: 90e0d4f0de19
Create Date: 2026-12-04 15:16:04.887734

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "dc71d8c00a08"
down_revision: str | Sequence[str] | None = "90e0d4f0de19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "gapadjustment",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("ADD", "EXCLUDE", name="adjustmentkind", native_enum=False),
            nullable=False,
        ),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("custom_skill_id", sa.Integer(), nullable=True),
        sa.Column(
            "level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=True,
        ),
        sa.Column("created_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["custom_skill_id"],
            ["custom_skills.id"],
        ),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_gapadjustment_one_skill"
        ),
        sa.CheckConstraint(
            "(kind = 'ADD') = (level IS NOT NULL)", name="ck_gapadjustment_level_when_adding"
        ),
    )
    with op.batch_alter_table("gapadjustment", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_gapadjustment_roadmap_id"), ["roadmap_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("gapadjustment", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_gapadjustment_roadmap_id"))

    op.drop_table("gapadjustment")
