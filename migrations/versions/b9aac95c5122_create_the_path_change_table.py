"""Create the path change table: the path diff of each path version

Revision ID: b9aac95c5122
Revises: 6ee07248b7d5
Create Date: 2026-12-04 20:15:13.191058

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b9aac95c5122"
down_revision: str | Sequence[str] | None = "6ee07248b7d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema: add the path change table."""
    op.create_table(
        "path_change",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("path_version_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("custom_skill_id", sa.Integer(), nullable=True),
        sa.Column(
            "target_level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.Enum("KEPT", "ADDED", "DROPPED", name="changekind", native_enum=False),
            nullable=False,
        ),
        sa.Column(
            "reason",
            sa.Enum(
                "COMPLETED",
                "STILL_NEEDED",
                "ADDED_BY_YOU",
                "IMPLIED",
                "NEEDED",
                "EXCLUDED",
                "AT_TARGET",
                "NOT_IN_GOAL",
                name="changereason",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("implied_for", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_path_change_one_skill"
        ),
        sa.ForeignKeyConstraint(
            ["custom_skill_id"],
            ["custom_skills.id"],
        ),
        sa.ForeignKeyConstraint(
            ["path_version_id"],
            ["path_version.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("path_version_id", "position"),
    )
    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_path_change_path_version_id"), ["path_version_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema: drop the path change table (path diffs are lost)."""
    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_path_change_path_version_id"))

    op.drop_table("path_change")
