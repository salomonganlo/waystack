"""Add cv and github_cv to the skill source enum

Written by hand, like 9b2b1da724f7. SQLite stores the enum as a VARCHAR sized to its
longest member, with no CHECK constraint: "GITHUB_CV" widens it from 8 to 9 characters.
The batch copy is given the table (`copy_from`), so `alembic upgrade --sql` needs no live
database to reflect. On downgrade, skills first added from a CV become manual ones, and
those detected by both import sources become GitHub ones.

Revision ID: a7c3e91f5b20
Revises: a571f4ce895c
Create Date: 2026-12-08 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7c3e91f5b20"
down_revision: str | Sequence[str] | None = "a571f4ce895c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_SOURCE = sa.Enum("MANUAL", "GITHUB", "PROGRESS", name="skillsource", native_enum=False)
NEW_SOURCE = sa.Enum(
    "MANUAL", "GITHUB", "CV", "GITHUB_CV", "PROGRESS", name="skillsource", native_enum=False
)


def _profile_skill(source: sa.Enum) -> sa.Table:
    """The profileskill table as this revision finds it, with `source` of the given type."""
    return sa.Table(
        "profileskill",
        sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("developer_id", sa.Integer(), sa.ForeignKey("developer.id"), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column(
            "custom_skill_id", sa.Integer(), sa.ForeignKey("custom_skills.id"), nullable=True
        ),
        sa.Column(
            "level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("years", sa.Integer(), nullable=False),
        sa.Column("source", source, nullable=False),
        sa.UniqueConstraint("developer_id", "custom_skill_id"),
        sa.UniqueConstraint("developer_id", "skill_id"),
        sa.Index("ix_profileskill_developer_id", "developer_id"),
    )


def upgrade() -> None:
    """Upgrade schema: widen the source column for "GITHUB_CV"."""
    with op.batch_alter_table("profileskill", copy_from=_profile_skill(OLD_SOURCE)) as batch_op:
        batch_op.alter_column("source", existing_type=OLD_SOURCE, type_=NEW_SOURCE)


def downgrade() -> None:
    """Downgrade schema: CV skills become manual ones, GitHub-and-CV skills GitHub ones."""
    op.execute("UPDATE profileskill SET source = 'MANUAL' WHERE source = 'CV'")
    op.execute("UPDATE profileskill SET source = 'GITHUB' WHERE source = 'GITHUB_CV'")
    with op.batch_alter_table("profileskill", copy_from=_profile_skill(NEW_SOURCE)) as batch_op:
        batch_op.alter_column("source", existing_type=NEW_SOURCE, type_=OLD_SOURCE)
