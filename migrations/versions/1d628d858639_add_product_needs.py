"""add product needs

Revision ID: 1d628d858639
Revises: eb6199cee021
Create Date: 2026-12-07 21:14:29.908450

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1d628d858639"
down_revision: str | Sequence[str] | None = "eb6199cee021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "product_needs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("taken_on", sa.Date(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("needs", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id"),
    )
    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.add_column(sa.Column("before_rank", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("after_rank", sa.Integer(), nullable=True))

    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "purpose", sa.Enum("JOB", "BUILD", name="purpose", native_enum=False), nullable=True
            )
        )
        batch_op.add_column(
            sa.Column("project_description", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_column("project_description")
        batch_op.drop_column("purpose")

    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.drop_column("after_rank")
        batch_op.drop_column("before_rank")

    op.drop_table("product_needs")
