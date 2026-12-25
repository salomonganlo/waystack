"""Create roadmap and roadmap target tables

Revision ID: 0c851892a6ee
Revises: 5cf38b648d5f
Create Date: 2026-12-04 14:57:29.004084

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0c851892a6ee"
down_revision: str | Sequence[str] | None = "5cf38b648d5f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "roadmap",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("developer_id", sa.Integer(), nullable=False),
        sa.Column(
            "goal_type",
            sa.Enum("ROLE", "PROJECT", "NEW_STACK", name="goaltype", native_enum=False),
            nullable=False,
        ),
        sa.Column("goal_text", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("template_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["developer_id"],
            ["developer.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_roadmap_developer_id"), ["developer_id"], unique=False)
        batch_op.create_index(
            "uq_roadmap_one_active_per_developer",
            ["developer_id"],
            unique=True,
            sqlite_where=sa.text("is_active"),
            postgresql_where=sa.text("is_active"),
        )

    op.create_table(
        "roadmaptarget",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=False),
        sa.Column(
            "level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id", "skill_id"),
    )
    with op.batch_alter_table("roadmaptarget", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_roadmaptarget_roadmap_id"), ["roadmap_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("roadmaptarget", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_roadmaptarget_roadmap_id"))

    op.drop_table("roadmaptarget")
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_index(
            "uq_roadmap_one_active_per_developer", sqlite_where=sa.text("is_active")
        )
        batch_op.drop_index(batch_op.f("ix_roadmap_developer_id"))

    op.drop_table("roadmap")
