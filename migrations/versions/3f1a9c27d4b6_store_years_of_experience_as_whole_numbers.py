"""Store years of experience as whole numbers

Stored years convert by the whole-years rule: 0 stays 0, anything between 0 and 1 becomes 1,
and from 1 on partial years are dropped. The downgrade turns them back into floats.

Revision ID: 3f1a9c27d4b6
Revises: 8ad4c7575f82
Create Date: 2026-12-05 09:30:00.000000

"""

import math
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

# revision identifiers, used by Alembic.
revision: str = "3f1a9c27d4b6"
down_revision: str | Sequence[str] | None = "8ad4c7575f82"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def whole_years(value: float) -> int:
    """A copy of `app.domain.profile.whole_years`: a migration must not change with the app."""
    return math.ceil(value) if 0 < value < 1 else math.floor(value)


def _convert_years() -> None:
    if context.is_offline_mode():  # no rows to read: the same rule as SQL
        op.execute(
            "UPDATE profileskill SET years = CASE WHEN years > 0 AND years < 1 THEN 1"
            " ELSE CAST(years AS INTEGER) END"
        )
        return
    connection = op.get_bind()
    for row_id, years in connection.execute(sa.text("SELECT id, years FROM profileskill")).all():
        connection.execute(
            sa.text("UPDATE profileskill SET years = :years WHERE id = :id"),
            {"years": whole_years(years), "id": row_id},
        )


def _profile_skills(years: sa.types.TypeEngine[float | int]) -> sa.Table:
    """The table as it is before the batch: given in full, so offline mode needs no reflection."""
    return sa.Table(
        "profileskill",
        sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("developer_id", sa.Integer(), sa.ForeignKey("developer.id"), nullable=False),
        sa.Column("skill_id", sa.Integer()),
        sa.Column("custom_skill_id", sa.Integer(), sa.ForeignKey("custom_skills.id")),
        sa.Column("level", sa.String(12), nullable=False),
        sa.Column("years", years, nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.UniqueConstraint("developer_id", "skill_id"),
        sa.UniqueConstraint("developer_id", "custom_skill_id"),
        sa.Index("ix_profileskill_developer_id", "developer_id"),
    )


def upgrade() -> None:
    _convert_years()
    with op.batch_alter_table(
        "profileskill", schema=None, copy_from=_profile_skills(sa.Float())
    ) as batch_op:
        batch_op.alter_column(
            "years", existing_type=sa.Float(), type_=sa.Integer(), existing_nullable=False
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "profileskill", schema=None, copy_from=_profile_skills(sa.Integer())
    ) as batch_op:
        batch_op.alter_column(
            "years", existing_type=sa.Integer(), type_=sa.Float(), existing_nullable=False
        )
