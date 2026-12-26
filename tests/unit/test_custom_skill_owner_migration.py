"""The migration that gives each custom skill an owner keeps all that refers to one (#260)."""

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine
from sqlmodel import create_engine

from app.config import PROJECT_ROOT
from tests.databases import SERVER

BEFORE, OWNED = "644cb4f3cda0", "c4e8a17d92b6"
ADA, BO, CY = 1, 2, 3  # Cy has no data at all
OF_ROADMAP = {10: ADA, 20: BO, 21: BO}
BASELINE = "AI-assisted coding"

OF_VERSION = "JOIN path_version v ON v.id = t.path_version_id JOIN roadmap o ON o.id = v.roadmap_id"
OWNER = {
    "profileskill": "JOIN profileskill o ON o.id = t.id",
    "roadmaptarget": "JOIN roadmap o ON o.id = t.roadmap_id",
    "gapadjustment": "JOIN roadmap o ON o.id = t.roadmap_id",
    "evidence_submission": "JOIN roadmap o ON o.id = t.roadmap_id",
    "step": OF_VERSION,
    "path_change": OF_VERSION,
}
"""Each table with a custom skill's ID (`t`), and the row `o` that has its developer."""


@pytest.fixture
def connection(empty_database_url: str) -> Iterator[Connection]:
    engine: Engine = create_engine(empty_database_url)
    with engine.begin() as connection:
        _migrate(connection, BEFORE)
        yield connection
    engine.dispose()


def _migrate(connection: Connection, revision: str, *, down: bool = False) -> None:
    config = Config(PROJECT_ROOT / "alembic.ini")
    config.attributes["connection"] = connection
    (command.downgrade if down else command.upgrade)(config, revision)


def _insert(connection: Connection, table: str, **values: Any) -> int:
    """A row with these values; the other required columns get any that fits. Its first key."""
    columns = sa.Table(table, sa.MetaData(), autoload_with=connection)
    fillers: dict[type, Any] = {str: "x", int: 1, bool: False, date: date(2026, 1, 1)}
    fillers[datetime] = datetime(2026, 1, 1, tzinfo=UTC)
    fillers[UUID] = uuid4()
    filled = {
        column.name: [] if isinstance(column.type, sa.JSON) else fillers[column.type.python_type]
        for column in columns.columns
        if not column.nullable and column.server_default is None and column.name != "id"
    }
    key = columns.primary_key.columns[0]
    if key.name == "id" and not isinstance(key.type, sa.Integer):  # the app makes this one
        filled["id"] = uuid4() if key.type.python_type is UUID else uuid4().hex
    result = connection.execute(columns.insert().values(filled | values).returning(key))
    return result.scalar_one()


def _custom_skill(connection: Connection, name: str) -> int:
    return _insert(connection, "custom_skills", name=name, name_key=name.lower())


def _post(*skills: str, **rest: Any) -> dict[str, Any]:
    return {"company": "Acme", "skills": list(skills), "candidates": ["c3po"], **rest}


def _fill(connection: Connection) -> None:
    """Ada and Bo both use Rust, everywhere; only Bo uses Elixir; Zig is only in stored market
    and needs data; nobody uses COBOL."""
    for developer, name in ((ADA, "ada"), (BO, "bo"), (CY, "cy")):
        _insert(connection, "developer", id=developer, email=f"{name}@example.com")
    ids = {name: _custom_skill(connection, name) for name in ("Rust", "Elixir", "COBOL", "Zig")}
    baseline = connection.execute(sa.text("SELECT id FROM custom_skills WHERE name LIKE 'AI-%'"))
    ids[BASELINE] = baseline.scalar_one()
    for developer in (BO, ADA):
        _insert(connection, "profileskill", developer_id=developer, custom_skill_id=ids["Rust"])
        _insert(connection, "profileskill", developer_id=developer, skill_id=75)
    for roadmap, developer in OF_ROADMAP.items():
        _insert(connection, "roadmap", id=roadmap, developer_id=developer)
        version = _insert(connection, "path_version", roadmap_id=roadmap)
        for position, name in enumerate(("Rust", BASELINE), start=1):
            uses = {"custom_skill_id": ids[name]}
            _insert(connection, "roadmaptarget", roadmap_id=roadmap, **uses)
            _insert(connection, "evidence_submission", roadmap_id=roadmap, **uses)
            in_version = uses | {"path_version_id": version, "position": position}
            _insert(connection, "step", **in_version)
            _insert(connection, "path_change", **in_version)
        _insert(
            connection, "gapadjustment", roadmap_id=roadmap, kind="EXCLUDE",
            custom_skill_id=ids["Rust"],
        )  # fmt: skip
        rust, zig = f"c{ids['Rust']}", f"c{ids['Zig']}"
        posts = [_post("75", rust, nice=[zig]), _post(rust)]  # an older post has no "nice"
        companies = [{"company": "Acme", "failed": False, "posts": [_post(zig, "12", nice=[])]}]
        _insert(
            connection, "market_snapshot", roadmap_id=roadmap, posts=posts,
            company_posts=companies if developer == BO else None,
        )  # fmt: skip
        _insert(connection, "running_check", roadmap_id=roadmap)
        _insert(connection, "paid_call", developer_id=developer)
        needs = [{"skill": rust}, {"name": "c1 billing"}, {"skill": "75"}]
        _insert(connection, "product_needs", roadmap_id=roadmap, needs=needs)
    _insert(connection, "roadmaptarget", roadmap_id=21, custom_skill_id=ids["Elixir"])


def _counts(connection: Connection) -> dict[str, int]:
    return {
        table: connection.execute(sa.text(f'SELECT count(*) FROM "{table}"')).scalar_one()
        for table in sa.inspect(connection).get_table_names()
        if table != "alembic_version"
    }


def _names(connection: Connection) -> dict[int, str]:
    rows = connection.execute(sa.text("SELECT id, name FROM custom_skills"))
    return {skill_id: name for skill_id, name in rows}


def _meaning(connection: Connection) -> dict[str, Any]:
    """Every row's custom skill by name, the stored JSON with names for its tokens, and the
    whole rows of the tables that know no skill but refer to a developer or a roadmap."""
    names = _names(connection)
    found: dict[str, Any] = {
        table: [
            (row_id, names[skill_id])
            for row_id, skill_id in connection.execute(
                sa.text(
                    f"SELECT id, custom_skill_id FROM {table}"
                    " WHERE custom_skill_id IS NOT NULL ORDER BY id"
                )
            )
        ]
        for table in OWNER
    }
    for table in ("paid_call", "running_check"):
        rows = connection.execute(sa.text(f"SELECT * FROM {table}"))
        found[table] = sorted(map(repr, rows))
    for column, table in (("posts", "market_snapshot"), ("company_posts", "market_snapshot"),
                          ("needs", "product_needs")):  # fmt: skip
        found[column] = [
            _named(value, names) for _, value in sorted(_json(connection, table, column).items())
        ]
    return found


def _json(connection: Connection, table: str, column: str) -> dict[int, Any]:
    """The stored JSON by its roadmap."""
    stored = sa.table(table, sa.column("roadmap_id"), sa.column(column, sa.JSON))
    rows = connection.execute(sa.select(stored.c.roadmap_id, stored.c[column]))
    return {roadmap: value for roadmap, value in rows}


def _named(value: Any, names: dict[int, str]) -> Any:
    if isinstance(value, dict):
        return {
            key: [names[int(t[1:])] if t[0] == "c" else t for t in inner]
            if key in ("skills", "nice")
            else names[int(inner[1:])]
            if key == "skill" and inner[0] == "c"
            else _named(inner, names)
            for key, inner in value.items()
        }
    return [_named(item, names) for item in value] if isinstance(value, list) else value


def _tokens(connection: Connection, roadmap: int) -> set[int]:
    """The custom skill IDs in the stored JSON of a roadmap, apart from typed names."""
    text = json.dumps(
        [_json(connection, "market_snapshot", "posts")[roadmap],
         _json(connection, "market_snapshot", "company_posts")[roadmap],
         _json(connection, "product_needs", "needs")[roadmap]]
    )  # fmt: skip
    return {int(token[1:]) for token in text.split('"') if token[:1] == "c" and token[1:].isdigit()}


def test_each_developer_gets_a_row_of_their_own_and_every_reference_follows(
    connection: Connection,
) -> None:
    _fill(connection)
    before, counts = _meaning(connection), _counts(connection)

    _migrate(connection, OWNED)

    assert _meaning(connection) == before
    owned = connection.execute(sa.text("SELECT developer_id, name FROM custom_skills")).all()
    assert sorted(tuple(row) for row in owned) == [
        (ADA, BASELINE), (ADA, "Rust"), (ADA, "Zig"),
        (BO, BASELINE), (BO, "Elixir"), (BO, "Rust"), (BO, "Zig"),
        (CY, BASELINE),
    ]  # fmt: skip
    assert _counts(connection) == counts | {"custom_skills": 8}  # was 5, COBOL among them
    for table, owner_row in OWNER.items():
        strangers = connection.execute(
            sa.text(
                f"SELECT t.id FROM {table} t {owner_row} JOIN custom_skills c"
                " ON c.id = t.custom_skill_id WHERE c.developer_id <> o.developer_id"
            )
        ).all()
        assert strangers == [], table
    rows = connection.execute(sa.text("SELECT id, developer_id FROM custom_skills"))
    owner = {skill_id: developer for skill_id, developer in rows}
    for roadmap, developer in OF_ROADMAP.items():
        assert {owner[skill] for skill in _tokens(connection, roadmap)} == {developer}


def test_downgrading_shares_the_rows_again(connection: Connection) -> None:
    _fill(connection)
    before, counts = _meaning(connection), _counts(connection)
    _migrate(connection, OWNED)

    _migrate(connection, BEFORE, down=True)

    assert _meaning(connection) == before
    assert _counts(connection) == counts | {"custom_skills": 4}  # COBOL is gone
    assert sorted(_names(connection).values()) == [BASELINE, "Elixir", "Rust", "Zig"]
    _migrate(connection, OWNED)
    assert _meaning(connection) == before


def test_downgrading_refuses_to_lose_a_spelling_and_changes_nothing(
    connection: Connection,
) -> None:
    _fill(connection)
    _migrate(connection, OWNED)
    connection.execute(
        sa.text("UPDATE custom_skills SET name = 'RUST' WHERE name = 'Rust' AND developer_id = 2")
    )
    before, counts = _meaning(connection), _counts(connection)

    with pytest.raises(RuntimeError, match="spell 1 custom skill name") as refused:
        _migrate(connection, BEFORE, down=True)

    assert "rust" not in str(refused.value).lower()  # a typed name stays out of the logs
    assert (_meaning(connection), _counts(connection)) == (before, counts)


@pytest.mark.parametrize(
    "change", ["DELETE FROM custom_skills", "UPDATE custom_skills SET name = 'AI-ASSISTED coding'"]
)
def test_every_developer_gets_the_baseline_skill_in_waystacks_own_spelling(
    connection: Connection, change: str
) -> None:
    """Whether its shared row is missing or has the spelling somebody typed."""
    for developer, name in ((ADA, "ada"), (BO, "bo")):
        _insert(connection, "developer", id=developer, email=f"{name}@example.com")
    connection.execute(sa.text(change))

    _migrate(connection, OWNED)

    rows = connection.execute(sa.text("SELECT developer_id, name, name_key FROM custom_skills"))
    key = BASELINE.lower()
    assert sorted(map(tuple, rows)) == [(ADA, BASELINE, key), (BO, BASELINE, key)]


def test_a_deleted_developer_takes_their_custom_skills_along(connection: Connection) -> None:
    """The database does it (Postgres; SQLite once foreign keys are on)."""
    _migrate(connection, OWNED)

    (key,) = sa.inspect(connection).get_foreign_keys("custom_skills")

    assert (key["referred_table"], key.get("options")) == ("developer", {"ondelete": "CASCADE"})


@pytest.mark.parametrize("down", [False, True])
def test_a_token_whose_skill_is_gone_is_dropped_and_never_names_a_new_copy(
    connection: Connection, down: bool
) -> None:
    """Its ID could be the one that the next copy gets, for anybody."""
    _fill(connection)
    if down:
        _migrate(connection, OWNED)
    last = max(_names(connection))
    gone = [f"c{last + n}" for n in range(1, 9)]
    connection.execute(sa.text("DELETE FROM product_needs WHERE roadmap_id = 10"))
    connection.execute(sa.text("DELETE FROM market_snapshot WHERE roadmap_id = 10"))
    posts = [_post("75", *gone, nice=gone)]
    companies = [{"company": "Acme", "failed": False, "posts": posts}]
    _insert(connection, "market_snapshot", roadmap_id=10, posts=posts, company_posts=companies)
    needs = [{"skill": gone[0]}, {"name": gone[1]}, {"skill": "75"}]
    _insert(connection, "product_needs", roadmap_id=10, needs=needs)

    _migrate(connection, BEFORE if down else OWNED, down=down)

    kept = [_post("75", nice=[])]
    assert _json(connection, "market_snapshot", "posts")[10] == kept
    assert _json(connection, "market_snapshot", "company_posts")[10][0]["posts"] == kept
    assert _json(connection, "product_needs", "needs")[10] == [{"name": gone[1]}, {"skill": "75"}]


@pytest.mark.skipif(SERVER is not None, reason="Postgres refuses such a row")
def test_stored_data_of_a_roadmap_that_is_gone_is_left_alone(connection: Connection) -> None:
    _fill(connection)
    posts = [_post("c1")]
    _insert(connection, "market_snapshot", roadmap_id=99, posts=posts)
    _insert(connection, "product_needs", roadmap_id=99, needs=[{"skill": "c1"}])

    _migrate(connection, OWNED)
    _migrate(connection, BEFORE, down=True)

    assert _json(connection, "market_snapshot", "posts")[99] == posts
    assert _json(connection, "product_needs", "needs")[99] == [{"skill": "c1"}]


@pytest.mark.skipif(SERVER is not None, reason="Postgres refuses such a row")
def test_a_new_copy_never_takes_an_id_that_a_damaged_row_refers_to(connection: Connection) -> None:
    _fill(connection)
    last = max(_names(connection))
    damaged = {
        _insert(connection, "profileskill", developer_id=CY, custom_skill_id=last + n): last + n
        for n in range(1, 9)
    }
    far = last + 20
    _insert(connection, "roadmaptarget", roadmap_id=99, custom_skill_id=far)

    _migrate(connection, OWNED)

    assert not _names(connection).keys() & {*damaged.values(), far}
    assert max(_names(connection)) > far  # and so will be every later one
    rows = connection.execute(sa.text("SELECT id, custom_skill_id FROM profileskill"))
    assert damaged.items() <= {row_id: skill_id for row_id, skill_id in rows}.items()
