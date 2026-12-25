"""Add the roadmap questions: hours per week, target date, preferred format

Revision ID: e2d903d9ac15
Revises: dc71d8c00a08
Create Date: 2026-12-04 15:45:19.773726

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e2d903d9ac15"
down_revision: str | Sequence[str] | None = "dc71d8c00a08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # Existing roadmaps get the defaults the form offers: 5 hours a week, hands-on.
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("hours_per_week", sa.Integer(), nullable=False, server_default="5")
        )
        batch_op.add_column(sa.Column("target_date", sa.Date(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "preferred_format",
                sa.Enum("VIDEO", "READING", "HANDS_ON", name="learningformat", native_enum=False),
                nullable=False,
                server_default="HANDS_ON",
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_column("preferred_format")
        batch_op.drop_column("target_date")
        batch_op.drop_column("hours_per_week")
