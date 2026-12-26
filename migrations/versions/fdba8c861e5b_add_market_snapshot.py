"""add market snapshot

Revision ID: fdba8c861e5b
Revises: f008ca1a5698
Create Date: 2026-12-07 07:16:57.422876

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "fdba8c861e5b"
down_revision: str | Sequence[str] | None = "f008ca1a5698"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "market_snapshot",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("roadmap_id", sa.Integer(), nullable=False),
        sa.Column("taken_on", sa.Date(), nullable=False),
        sa.Column(
            "scope",
            sa.Enum(
                "TARGET_DOMAIN",
                "DOMAIN_EXPERIENCE",
                "ROLE_ALONE",
                name="searchscope",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("domain", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("target_domain", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("query", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("widened", sa.Boolean(), nullable=False),
        sa.Column("posts", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["roadmap_id"],
            ["roadmap.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("roadmap_id"),
    )
    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.add_column(sa.Column("before_percent", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("after_percent", sa.Integer(), nullable=True))

    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.add_column(sa.Column("market_min_posts", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_column("market_min_posts")

    with op.batch_alter_table("path_change", schema=None) as batch_op:
        batch_op.drop_column("after_percent")
        batch_op.drop_column("before_percent")

    op.drop_table("market_snapshot")
