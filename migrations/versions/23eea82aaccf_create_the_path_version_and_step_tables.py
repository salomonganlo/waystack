"""Create the path version and step tables

Revision ID: 23eea82aaccf
Revises: e2d903d9ac15
Create Date: 2026-12-04 15:48:02.458331

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "23eea82aaccf"
down_revision: str | Sequence[str] | None = "e2d903d9ac15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "path_version",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("created_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id", "number"),
    )
    with op.batch_alter_table("path_version", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_path_version_roadmap_id"), ["roadmap_id"], unique=False
        )

    op.create_table(
        "step",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("path_version_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("custom_skill_id", sa.Integer(), nullable=True),
        sa.Column(
            "current_level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=True,
        ),
        sa.Column(
            "target_level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("objective", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("checkpoint", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("why_now", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("resources", sa.JSON(), nullable=False),
        sa.Column("estimate_hours", sa.Integer(), nullable=False),
        sa.Column("estimate_weeks", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "DONE", "DONE_SELF_REPORTED", name="stepstatus", native_enum=False),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)", name="ck_step_one_skill"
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
    with op.batch_alter_table("step", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_step_path_version_id"), ["path_version_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("step", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_step_path_version_id"))

    op.drop_table("step")
    with op.batch_alter_table("path_version", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_path_version_roadmap_id"))

    op.drop_table("path_version")
