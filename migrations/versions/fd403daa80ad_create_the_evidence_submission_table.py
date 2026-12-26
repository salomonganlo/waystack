"""Create the evidence submission table

Revision ID: fd403daa80ad
Revises: b9aac95c5122
Create Date: 2026-12-04 20:44:02.190718

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "fd403daa80ad"
down_revision: str | Sequence[str] | None = "b9aac95c5122"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "evidence_submission",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("custom_skill_id", sa.Integer(), nullable=True),
        sa.Column("text", sqlmodel.sql.sqltypes.AutoString(length=10000), nullable=False),
        sa.Column("link", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("link_read", sa.Boolean(), nullable=True),
        sa.Column(
            "verdict", sa.Enum("DONE", "NOT_YET", name="verdict", native_enum=False), nullable=True
        ),
        sa.Column("hint", sqlmodel.sql.sqltypes.AutoString(length=300), nullable=True),
        sa.Column("ai_available", sa.Boolean(), nullable=False),
        sa.Column("created_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.CheckConstraint(
            "(skill_id IS NULL) != (custom_skill_id IS NULL)",
            name="ck_evidence_submission_one_skill",
        ),
        sa.ForeignKeyConstraint(
            ["custom_skill_id"],
            ["custom_skills.id"],
        ),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("evidence_submission", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_evidence_submission_roadmap_id"), ["roadmap_id"], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("evidence_submission", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_evidence_submission_roadmap_id"))

    op.drop_table("evidence_submission")
