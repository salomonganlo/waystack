"""Let roadmap targets be custom skills and record the goal source

Revision ID: 18ef765fb5ec
Revises: 23eea82aaccf
Create Date: 2026-12-04 16:05:15.741522

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "18ef765fb5ec"
down_revision: str | Sequence[str] | None = "23eea82aaccf"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _roadmap_target(*, with_custom_skills: bool) -> sa.Table:
    """The roadmaptarget table before (graph skills only) or after this revision, so batch
    mode needs no reflection and an offline `--sql` run works too."""
    custom = (
        [
            sa.Column("custom_skill_id", sa.Integer(), nullable=True),
            sa.ForeignKeyConstraint(
                ["custom_skill_id"], ["custom_skills.id"], name="fk_roadmaptarget_custom_skill"
            ),
            sa.UniqueConstraint(
                "roadmap_id", "custom_skill_id", name="uq_roadmaptarget_roadmap_custom_skill"
            ),
            sa.CheckConstraint(
                "(skill_id IS NULL) != (custom_skill_id IS NULL)",
                name="ck_roadmaptarget_one_skill",
            ),
        ]
        if with_custom_skills
        else []
    )
    return sa.Table(
        "roadmaptarget",
        sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("roadmap_id", sa.Integer(), sa.ForeignKey("roadmap.id"), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=with_custom_skills),
        sa.Column(
            "level",
            sa.Enum(
                "BEGINNER", "INTERMEDIATE", "ADVANCED", "EXPERT", name="level", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.UniqueConstraint("roadmap_id", "skill_id"),
        sa.Index("ix_roadmaptarget_roadmap_id", "roadmap_id"),
        *custom,
    )


def upgrade() -> None:
    """Upgrade schema."""
    # Existing roadmaps were all made from a goal template.
    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "goal_source",
                sa.Enum("TEMPLATE", "AI", "FALLBACK", name="goalsource", native_enum=False),
                nullable=False,
                server_default="TEMPLATE",
            )
        )
        batch_op.add_column(
            sa.Column("ai_unavailable_reason", sqlmodel.sql.sqltypes.AutoString(), nullable=True)
        )

    # A target is a graph skill or (from a goal interpreted by AI) a custom skill.
    with op.batch_alter_table(
        "roadmaptarget", schema=None, copy_from=_roadmap_target(with_custom_skills=False)
    ) as batch_op:
        batch_op.add_column(sa.Column("custom_skill_id", sa.Integer(), nullable=True))
        batch_op.alter_column("skill_id", existing_type=sa.INTEGER(), nullable=True)
        batch_op.create_unique_constraint(
            "uq_roadmaptarget_roadmap_custom_skill", ["roadmap_id", "custom_skill_id"]
        )
        batch_op.create_foreign_key(
            "fk_roadmaptarget_custom_skill", "custom_skills", ["custom_skill_id"], ["id"]
        )
        batch_op.create_check_constraint(
            "ck_roadmaptarget_one_skill", "(skill_id IS NULL) != (custom_skill_id IS NULL)"
        )


def downgrade() -> None:
    """Downgrade schema."""
    # Custom-skill targets have no place in the older schema.
    op.execute("DELETE FROM roadmaptarget WHERE custom_skill_id IS NOT NULL")
    with op.batch_alter_table(
        "roadmaptarget", schema=None, copy_from=_roadmap_target(with_custom_skills=True)
    ) as batch_op:
        batch_op.drop_constraint("ck_roadmaptarget_one_skill", type_="check")
        batch_op.drop_constraint("fk_roadmaptarget_custom_skill", type_="foreignkey")
        batch_op.drop_constraint("uq_roadmaptarget_roadmap_custom_skill", type_="unique")
        batch_op.alter_column("skill_id", existing_type=sa.INTEGER(), nullable=False)
        batch_op.drop_column("custom_skill_id")

    with op.batch_alter_table("roadmap", schema=None) as batch_op:
        batch_op.drop_column("ai_unavailable_reason")
        batch_op.drop_column("goal_source")
