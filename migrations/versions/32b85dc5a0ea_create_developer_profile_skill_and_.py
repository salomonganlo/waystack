"""Create developer, profile skill and custom skill tables

Revision ID: 32b85dc5a0ea
Revises:
Create Date: 2026-12-04 14:15:16.633777

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "32b85dc5a0ea"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "custom_skills",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("custom_skills", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_custom_skills_name"), ["name"], unique=True)

    op.create_table(
        "developer",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("display_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("developer", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_developer_email"), ["email"], unique=True)

    op.create_table(
        "profileskill",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("developer_id", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("custom_skill_id", sa.Integer(), nullable=True),
        sa.Column(
            "level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("years", sa.Float(), nullable=False),
        sa.Column(
            "source", sa.Enum("MANUAL", name="skillsource", native_enum=False), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["custom_skill_id"],
            ["custom_skills.id"],
        ),
        sa.ForeignKeyConstraint(
            ["developer_id"],
            ["developer.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("developer_id", "custom_skill_id"),
        sa.UniqueConstraint("developer_id", "skill_id"),
    )
    with op.batch_alter_table("profileskill", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_profileskill_developer_id"), ["developer_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("profileskill", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_profileskill_developer_id"))

    op.drop_table("profileskill")
    with op.batch_alter_table("developer", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_developer_email"))

    op.drop_table("developer")
    with op.batch_alter_table("custom_skills", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_custom_skills_name"))

    op.drop_table("custom_skills")
