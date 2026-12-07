"""add target companies

Revision ID: eb6199cee021
Revises: fdba8c861e5b
Create Date: 2026-12-07 19:49:34.449246

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "eb6199cee021"
down_revision: str | Sequence[str] | None = "fdba8c861e5b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "target_company",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=60), nullable=False),
        sa.Column("name_key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("domain", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id", "name_key"),
    )
    with op.batch_alter_table("target_company", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_target_company_roadmap_id"), ["roadmap_id"], unique=False
        )

    with op.batch_alter_table("market_snapshot", schema=None) as batch_op:
        batch_op.add_column(sa.Column("company_posts", sa.JSON(), nullable=True))



def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("market_snapshot", schema=None) as batch_op:
        batch_op.drop_column("company_posts")

    with op.batch_alter_table("target_company", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_target_company_roadmap_id"))

    op.drop_table("target_company")
