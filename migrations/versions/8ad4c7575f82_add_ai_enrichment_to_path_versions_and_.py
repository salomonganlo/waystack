"""Add the AI enrichment of path versions: step text and resource sources, the summary

Steps stored before are "pending": the path view asks for their enrichment.

Revision ID: 8ad4c7575f82
Revises: 873c7fa21bed
Create Date: 2026-12-05 06:09:53.884118

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8ad4c7575f82"
down_revision: str | Sequence[str] | None = "873c7fa21bed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TEXT_SOURCE = sa.Enum("PENDING", "AI", "FALLBACK", name="textsource", native_enum=False)


def upgrade() -> None:
    with op.batch_alter_table("path_version", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("enrichment_attempts", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(
            sa.Column("summary", sqlmodel.sql.sqltypes.AutoString(length=600), nullable=True)
        )
        batch_op.add_column(
            sa.Column("summary_source", TEXT_SOURCE, server_default="PENDING", nullable=False)
        )
        batch_op.add_column(
            sa.Column("ai_unavailable_reason", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        )

    with op.batch_alter_table("step", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("text_source", TEXT_SOURCE, server_default="PENDING", nullable=False)
        )
        batch_op.add_column(
            sa.Column("resources_source", TEXT_SOURCE, server_default="PENDING", nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("step", schema=None) as batch_op:
        batch_op.drop_column("resources_source")
        batch_op.drop_column("text_source")

    with op.batch_alter_table("path_version", schema=None) as batch_op:
        batch_op.drop_column("ai_unavailable_reason")
        batch_op.drop_column("summary_source")
        batch_op.drop_column("summary")
        batch_op.drop_column("enrichment_attempts")
