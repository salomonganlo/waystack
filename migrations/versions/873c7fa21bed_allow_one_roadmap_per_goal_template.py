"""Allow one roadmap per goal template and developer: choosing it again reopens it

Developers had at most one roadmap before, so no existing rows can clash.

Revision ID: 873c7fa21bed
Revises: fd403daa80ad
Create Date: 2026-12-04 21:19:07.852446

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "873c7fa21bed"
down_revision: str | Sequence[str] | None = "fd403daa80ad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FROM_A_TEMPLATE = sa.text("goal_source = 'TEMPLATE'")


def upgrade() -> None:
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.create_index(
            "uq_roadmap_one_per_goal_template",
            ["developer_id", "template_id"],
            unique=True,
            sqlite_where=FROM_A_TEMPLATE,
            postgresql_where=FROM_A_TEMPLATE,
        )


def downgrade() -> None:
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_index("uq_roadmap_one_per_goal_template", sqlite_where=FROM_A_TEMPLATE)
