"""give custom skills an owner

A custom skill was one row for every developer who used it; now it belongs to one developer
(#260). Written by hand:

- each developer who refers to a custom skill gets a row of their own, with the stored name:
  the first of them keeps the row and its ID, the others get a copy, and all that is theirs
  points at it (`REFERENCES`, and the `c<id>` tokens in JSON). Who typed the name was never
  stored, so every copy starts with the one spelling there was;
- every developer gets their own baseline skill, under Waystack's own spelling: the app no
  longer has one to share;
- a row nobody refers to is dropped: it has no owner, and no page showed it;
- a JSON token whose skill no longer exists is dropped: its ID could be the next copy's.

The downgrade merges the rows of one name into the oldest. The old table has room for one
spelling only, so it refuses, before any change, when developers spell a name differently.

Offline (`--sql`) there are no rows to read. The script fits a database without developers;
in any other, a row without an owner stops it.

Revision ID: c4e8a17d92b6
Revises: 644cb4f3cda0
Create Date: 2026-12-25 15:20:00.000000

"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import count, repeat
from typing import Any

import sqlalchemy as sa
from alembic import context, op
from sqlmodel.sql.sqltypes import AutoString

# revision identifiers, used by Alembic.
revision: str = "c4e8a17d92b6"
down_revision: str | Sequence[str] | None = "644cb4f3cda0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BASELINE_NAME, BASELINE_KEY = "AI-assisted coding", "ai-assisted coding"
OWNER_KEY = "fk_custom_skills_developer_id"
ONE_PER_OWNER = "uq_custom_skills_developer_id_name_key"


def _table(name: str, *columns: str, json: Sequence[str] = ()) -> sa.TableClause:
    return sa.table(
        name,
        sa.column("id", sa.Integer),
        *(sa.column(column, sa.Integer) for column in columns),
        *(sa.column(column, sa.JSON) for column in json),
    )


developers = _table("developer")
custom_skills = sa.table(
    "custom_skills",
    sa.column("id", sa.Integer),
    sa.column("developer_id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("name_key", sa.String),
)
roadmaps = _table("roadmap", "developer_id")
versions = _table("path_version", "roadmap_id")

owner_of_roadmap = sa.select(roadmaps.c.id, roadmaps.c.developer_id).subquery()
owner_of_version = (
    sa.select(versions.c.id, roadmaps.c.developer_id)
    .join_from(versions, roadmaps, versions.c.roadmap_id == roadmaps.c.id)
    .subquery()
)
owner_of_developer = sa.select(developers.c.id, developers.c.id.label("developer_id")).subquery()

REFERENCES = [
    (_table(name, parent, "custom_skill_id"), parent, owner)
    for name, parent, owner in (
        ("profileskill", "developer_id", owner_of_developer),
        ("roadmaptarget", "roadmap_id", owner_of_roadmap),
        ("gapadjustment", "roadmap_id", owner_of_roadmap),
        ("evidence_submission", "roadmap_id", owner_of_roadmap),
        ("step", "path_version_id", owner_of_version),
        ("path_change", "path_version_id", owner_of_version),
    )
]
"""Each table with a `custom_skill_id`, its column that leads to a developer, and how."""

type Tokens = Callable[[str], str | None]
"""What a skill token stored in JSON becomes: `12` is a graph skill, `c3` a custom skill. None:
its skill is gone, and so is the token."""


def _posts(posts: Iterable[dict[str, Any]], tokens: Tokens) -> list[dict[str, Any]]:
    return [
        post
        | {
            key: [new for token in post[key] if (new := tokens(token))]
            for key in ("skills", "nice")
            if key in post
        }
        for post in posts
    ]


def _company_posts(groups: Iterable[dict[str, Any]], tokens: Tokens) -> list[dict[str, Any]]:
    return [group | {"posts": _posts(group["posts"], tokens)} for group in groups]


def _needs(needs: Iterable[dict[str, str]], tokens: Tokens) -> list[dict[str, str]]:
    rewritten: list[dict[str, str]] = []
    for need in needs:
        if "skill" not in need:  # a name that no skill had
            rewritten.append(need)
        elif token := tokens(need["skill"]):
            rewritten.append(need | {"skill": token})
    return rewritten


JSON_REFERENCES: list[tuple[sa.TableClause, dict[str, Callable[..., Any]]]] = [
    (
        _table("market_snapshot", "roadmap_id", json=("posts", "company_posts")),
        {"posts": _posts, "company_posts": _company_posts},
    ),
    (_table("product_needs", "roadmap_id", json=("needs",)), {"needs": _needs}),
]
"""Each table with skill tokens in JSON, and how to rewrite each of its columns."""


def _rewrite_json(connection: sa.Connection, new_id: Callable[[int, int], int | None]) -> None:
    """Give every custom skill token the ID `new_id(developer, old ID)`; None drops it. A row
    whose roadmap is gone (SQLite does not refuse one) is nobody's, and stays as it is."""
    for table, columns in JSON_REFERENCES:
        row_ids = connection.execute(sa.select(table.c.id).order_by(table.c.id)).scalars().all()
        for row_id in row_ids:  # one at a time: a snapshot can be large
            row = connection.execute(
                sa.select(owner_of_roadmap.c.developer_id, *(table.c[name] for name in columns))
                .join_from(table, owner_of_roadmap, table.c.roadmap_id == owner_of_roadmap.c.id)
                .where(table.c.id == row_id)
            ).one_or_none()
            if row is None:
                continue

            def tokens(token: str, developer: int = row.developer_id) -> str | None:
                if not token.startswith("c"):
                    return token
                skill_id = new_id(developer, int(token[1:]))
                return None if skill_id is None else f"c{skill_id}"

            stored = {name: row._mapping[name] for name in columns}
            changed = {
                name: rewritten
                for name, rewrite in columns.items()
                if stored[name] and (rewritten := rewrite(stored[name], tokens)) != stored[name]
            }
            if changed:
                connection.execute(table.update().where(table.c.id == row_id).values(changed))


def _users(connection: sa.Connection) -> dict[int, set[int]]:
    """The developers who refer to each custom skill."""
    users: dict[int, set[int]] = defaultdict(set)
    for table, parent, owner in REFERENCES:
        for skill_id, developer in connection.execute(
            sa.select(table.c.custom_skill_id, owner.c.developer_id)
            .join_from(table, owner, table.c[parent] == owner.c.id)
            .where(table.c.custom_skill_id.is_not(None))
            .distinct()
        ):
            users[skill_id].add(developer)

    def note(developer: int, skill_id: int) -> int:
        users[skill_id].add(developer)
        return skill_id

    _rewrite_json(connection, note)  # it changes nothing: each token keeps its ID
    return users


def _give_owners(connection: sa.Connection) -> None:
    users = _users(connection)
    everyone = connection.execute(sa.select(developers.c.id)).scalars().all()
    new_ids = _new_ids(connection)
    copies: dict[tuple[int, int], int] = {}  # (developer, shared row) -> their own copy
    unused: list[int] = []
    has_baseline = False
    shared = connection.execute(
        sa.select(custom_skills.c.id, custom_skills.c.name, custom_skills.c.name_key).order_by(
            custom_skills.c.id
        )
    ).all()
    for skill_id, name, key in shared:
        owners = users[skill_id]
        if key == BASELINE_KEY:
            has_baseline = True
            name, owners = BASELINE_NAME, set(everyone)
        if not owners:
            unused.append(skill_id)
            continue
        first, *others = sorted(owners)
        connection.execute(
            custom_skills.update()
            .where(custom_skills.c.id == skill_id)
            .values(developer_id=first, name=name)
        )
        for developer in others:
            copies[developer, skill_id] = _insert(connection, new_ids, developer, name, key)
    if not has_baseline:
        for developer in everyone:
            _insert(connection, new_ids, developer, BASELINE_NAME, BASELINE_KEY)

    for (developer, shared_id), own_id in copies.items():
        for table, parent, owner in REFERENCES:
            connection.execute(
                table.update()
                .where(
                    table.c.custom_skill_id == shared_id,
                    table.c[parent].in_(
                        sa.select(owner.c.id).where(owner.c.developer_id == developer)
                    ),
                )
                .values(custom_skill_id=own_id)
            )
    own_ids = {skill_id: skill_id for skill_id, _, _ in shared}
    _rewrite_json(connection, lambda developer, old: copies.get((developer, old), own_ids.get(old)))
    for skill_id in unused:
        connection.execute(custom_skills.delete().where(custom_skills.c.id == skill_id))


def _new_ids(connection: sa.Connection) -> Iterator[int | None]:
    """The IDs of the copies; None leaves it to the database. SQLite would take the next one
    after the last row, though a damaged file can have a row that refers to it already."""
    if connection.dialect.name != "sqlite":
        return repeat(None)
    columns = [custom_skills.c.id, *(table.c.custom_skill_id for table, _, _ in REFERENCES)]
    highest = (connection.execute(sa.select(sa.func.max(column))).scalar() for column in columns)
    return count(max(found or 0 for found in highest) + 1)


def _insert(
    connection: sa.Connection, new_ids: Iterator[int | None], developer: int, name: str, key: str
) -> int:
    values: dict[str, Any] = {"developer_id": developer, "name": name, "name_key": key}
    if (new_id := next(new_ids)) is not None:
        values["id"] = new_id
    return connection.execute(
        custom_skills.insert().values(values).returning(custom_skills.c.id)
    ).scalar_one()


def _with_nullable_owner() -> sa.Table:
    """The table before its last change: what SQLite's table copy starts from."""
    return sa.Table(
        "custom_skills",
        sa.MetaData(),
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", AutoString(), nullable=False),
        sa.Column("name_key", AutoString(), nullable=False),
        sa.Column("developer_id", sa.Integer(), nullable=True),
    )


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("custom_skills", schema=None) as batch_op:
        batch_op.add_column(sa.Column("developer_id", sa.Integer(), nullable=True))
        batch_op.drop_index(batch_op.f("ix_custom_skills_name_key"))
        batch_op.drop_index(batch_op.f("ix_custom_skills_name"))

    if context.is_offline_mode():
        op.execute(custom_skills.delete().where(~sa.exists(sa.select(developers.c.id))))
    else:
        _give_owners(op.get_bind())

    with op.batch_alter_table(
        "custom_skills", schema=None, copy_from=_with_nullable_owner()
    ) as batch_op:
        batch_op.alter_column("developer_id", existing_type=sa.Integer(), nullable=False)
        batch_op.create_foreign_key(
            OWNER_KEY, "developer", ["developer_id"], ["id"], ondelete="CASCADE"
        )
        batch_op.create_unique_constraint(ONE_PER_OWNER, ["developer_id", "name_key"])


def _merge_owners(connection: sa.Connection) -> None:
    """One row for each name again: the oldest one, which every reference then points at."""
    rows = connection.execute(
        sa.select(custom_skills.c.id, custom_skills.c.name, custom_skills.c.name_key).order_by(
            custom_skills.c.id
        )
    ).all()
    spellings: dict[str, set[str]] = defaultdict(set)
    kept: dict[str, int] = {}
    kept_ids: dict[int, int] = {}  # each row -> the one kept
    for skill_id, name, key in rows:
        spellings[key].add(name)
        kept_ids[skill_id] = kept.setdefault(key, skill_id)
    if differ := sum(len(names) > 1 for names in spellings.values()):
        raise RuntimeError(
            f"Cannot downgrade: developers spell {differ} custom skill name(s) differently, and"
            " the older schema keeps one spelling for everyone. Nothing was changed. Restore a"
            " backup from before the upgrade, or give those rows of custom_skills the same name."
        )
    merged = {old: kept_id for old, kept_id in kept_ids.items() if old != kept_id}
    for table, _, _ in REFERENCES:
        for old, kept_id in merged.items():
            connection.execute(
                table.update().where(table.c.custom_skill_id == old).values(custom_skill_id=kept_id)
            )
    _rewrite_json(connection, lambda _, old: kept_ids.get(old))
    for old in merged:
        connection.execute(custom_skills.delete().where(custom_skills.c.id == old))


def downgrade() -> None:
    """Downgrade schema."""
    if not context.is_offline_mode():
        _merge_owners(op.get_bind())

    with op.batch_alter_table("custom_skills", schema=None) as batch_op:
        batch_op.drop_constraint(ONE_PER_OWNER, type_="unique")
        batch_op.drop_constraint(OWNER_KEY, type_="foreignkey")
        batch_op.drop_column("developer_id")
        batch_op.create_index(batch_op.f("ix_custom_skills_name"), ["name"], unique=True)
        batch_op.create_index(batch_op.f("ix_custom_skills_name_key"), ["name_key"], unique=True)

    # The one every developer shares; without developers there is none left to keep.
    op.execute(
        "INSERT INTO custom_skills (name, name_key)"
        " VALUES ('AI-assisted coding', 'ai-assisted coding') ON CONFLICT (name_key) DO NOTHING"
    )
