"""Capability 1 — skill profile, through the HTTP seam (TestClient + temporary SQLite)."""

import logging
import re
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from typing import cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlmodel import Session, create_engine, delete, select

from app.config import ModelChoice, Settings
from app.domain.gap import BASELINE_SKILL_NAME
from app.domain.github_import import FailureCause, Repo
from app.domain.profile import YEARS_ERROR
from app.github import GitHubError
from app.github_import import MAX_CONFIRMED_SKILLS
from app.main import create_app
from app.models import CustomSkill, Developer, PathVersion
from app.profile_settings import UNKNOWN_MODEL
from app.web import get_today
from tests.conftest import (
    FAKE_SESSION_KEY,
    LOCAL_URL,
    TOKEN_META,
    CsrfTestClient,
    FakeChatModel,
    FakeGitHub,
    busy_text,
    use_chat_models,
)
from tests.databases import SERVER, another_connection, stored_rows, write_at_once


def test_without_a_session_the_root_page_shows_the_profile_picker(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert "New profile" in response.text
    assert 'name="display_name"' in response.text
    assert 'name="email"' in response.text


def create_developer(
    client: TestClient, display_name: str = "Ada Example", email: str = "ada@example.com"
):
    return client.post("/developers", data={"display_name": display_name, "email": email})


def test_creating_a_profile_opens_the_skill_profile_page(client: TestClient) -> None:
    response = create_developer(client)

    assert response.status_code == 200
    assert response.url.path == "/profile"
    assert "Ada Example" in response.text
    assert "Skill profile" in response.text


def test_with_a_valid_session_the_root_page_redirects_to_the_skill_profile(
    client: TestClient,
) -> None:
    create_developer(client)

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/profile"


@pytest.mark.parametrize(
    ("display_name", "email", "message"),
    [
        ("", "ada@example.com", "Display name is required"),
        ("   ", "ada@example.com", "Display name is required"),
        ("Ada Example", "", "valid email"),
        ("Ada Example", "not-an-email", "valid email"),
    ],
    ids=["no-name", "blank-name", "no-email", "bad-email"],
)
def test_creating_a_profile_requires_a_name_and_a_valid_email(
    client: TestClient, display_name: str, email: str, message: str
) -> None:
    response = create_developer(client, display_name, email)

    assert response.status_code == 422
    assert message in response.text
    assert "New profile" in response.text


def test_a_display_name_over_80_characters_is_refused_with_its_own_message(
    client: TestClient,
) -> None:
    response = create_developer(client, "A" * 81)

    assert response.status_code == 422
    assert "Display name must be 80 characters or fewer." in response.text
    assert "Display name is required." not in response.text


def test_a_display_name_of_exactly_80_characters_is_accepted(client: TestClient) -> None:
    response = create_developer(client, "A" * 80)

    assert response.status_code == 200
    assert response.url.path == "/profile"


def test_creating_a_profile_with_a_taken_email_is_refused(client: TestClient) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    client.cookies.clear()

    response = create_developer(client, "Another Ada", "ADA@example.com")

    assert response.status_code == 422
    assert "already exists" in response.text
    assert client.get("/").text.count("ada@example.com") == 1


def test_picking_an_existing_developer_opens_their_skill_profile(client: TestClient) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    create_developer(client, "Bo Example", "bo@example.com")
    client.cookies.clear()
    picker = client.get("/")
    assert "Ada Example" in picker.text
    assert "bo@example.com" in picker.text

    response = client.post("/developers/1/select")

    assert response.url.path == "/profile"
    assert "Ada Example" in response.text


def test_picking_an_unknown_developer_returns_404(client: TestClient) -> None:
    assert client.post("/developers/999/select").status_code == 404


HTMX = {"HX-Request": "true"}
FULL_WIDTH_PYTHON = "\uff30\uff39\uff34\uff28\uff2f\uff2e"
FULL_WIDTH_RUST = "\uff32\uff35\uff33\uff34"
NEXT_JS = 113


def profile_row(page: str, marker: str) -> str:
    """The opening tag of the skill profile row carrying `marker`."""
    rows = [tag for tag in page.split("<tr ")[1:] if marker in tag.split(">", 1)[0]]
    assert len(rows) == 1, f"expected one row with {marker}, found {len(rows)}"
    return rows[0].split(">", 1)[0]


def add_graph_skill(
    client: TestClient, skill_id: int | str, level: str = "Intermediate", years: str = "2"
):
    return client.post(
        "/profile/skills",
        data={"skill_id": str(skill_id), "level": level, "years": years},
        headers=HTMX,
    )


def test_the_skill_select_lists_all_100_graph_skills_with_their_parent_path(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    assert page.count('class="graph-skill-option"') == 100
    assert "JavaScript › Node.js › Next.js" in page


def test_the_skill_select_can_be_searched(client: TestClient) -> None:
    create_developer(client)

    options = client.get("/profile/skill-options", params={"q": "node"}, headers=HTMX).text

    assert "JavaScript › Node.js" in options
    assert "JavaScript › Node.js › Next.js" in options
    assert "Python" not in options


VOID_TAGS = {"area", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}


class SkillSearchForm(HTMLParser):
    """The search input of the graph-skill form, the attributes it inherits, and the form."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[dict[str, str | None]] = []
        self.search: list[dict[str, str | None]] = []  # the input, then its ancestors
        self.form: dict[str, str | None] = {}
        self.selects: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if found.get("hx-get") == "/profile/skill-options":
            self.search = [found, *reversed(self.open)]
            self.form = next(a for a in reversed(self.open) if a.get("hx-post"))
        if tag == "select" and found.get("id"):
            self.selects[found["id"] or ""] = found
        if tag not in VOID_TAGS:
            self.open.append(found)

    def handle_endtag(self, tag: str) -> None:
        if tag not in VOID_TAGS and self.open:
            self.open.pop()

    def inherited(self, attribute: str, default: str) -> str:
        """The value htmx uses for `attribute` on the search input (own, else nearest ancestor)."""
        return next((a[attribute] or "" for a in self.search if attribute in a), default)


def test_searching_then_adding_a_graph_skill_keeps_the_select_and_stores_it(
    client: TestClient,
) -> None:
    create_developer(client)
    form = SkillSearchForm()
    form.feed(client.get("/profile").text)
    target = form.inherited("hx-target", "this").removeprefix("#")

    # The search fills the select in place, so the select (and its skill_id name) survives.
    assert form.inherited("hx-swap", "innerHTML") == "innerHTML"
    assert form.selects[target]["name"] == "skill_id"

    options = client.get(form.search[0]["hx-get"] or "", params={"q": "Next"}, headers=HTMX).text
    picked = re.search(r'value="(\d+)">[^<]*› Next\.js<', options)
    assert picked, options
    response = client.post(
        form.form["hx-post"] or "",
        data={"skill_id": picked[1], "level": "Intermediate", "years": "2"},
        headers=HTMX,
    )

    assert response.status_code == 200
    row = profile_row(client.get("/profile").text, f'data-skill-id="{NEXT_JS}"')
    assert 'data-source="manual"' in row


def test_adding_a_graph_skill_stores_level_years_and_manual_source(client: TestClient) -> None:
    create_developer(client)

    response = add_graph_skill(client, NEXT_JS, "Intermediate", "3")

    assert response.status_code == 200
    assert "<html" not in response.text  # an HTMX partial, not a full page
    assert "JavaScript › Node.js › Next.js" in response.text
    page = client.get("/profile").text
    row = profile_row(page, f'data-skill-id="{NEXT_JS}"')
    for shown in ('data-level="Intermediate"', 'data-years="3"', 'data-source="manual"'):
        assert shown in row


def test_adding_the_same_graph_skill_twice_updates_it(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, NEXT_JS, "Beginner", "1")

    add_graph_skill(client, NEXT_JS, "Advanced", "3")

    page = client.get("/profile").text
    assert page.count(f'data-skill-id="{NEXT_JS}"') == 1
    row = profile_row(page, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Advanced"' in row
    assert 'data-years="3"' in row


def test_adding_an_unknown_graph_skill_is_refused(client: TestClient) -> None:
    create_developer(client)

    response = add_graph_skill(client, 999_999)

    assert response.status_code == 422
    assert "not in the skill graph" in response.text


@pytest.mark.parametrize(
    "skill_id",
    ["²", "٣", "١١٣", "-1", "1.5", "abc", "", "1" * 30, "9" * 5000],
    ids=[
        "superscript-two",
        "arabic-indic-three",
        "arabic-indic-next-js",
        "negative",
        "decimal",
        "letters",
        "empty",
        "30-digits",
        "5000-digits",
    ],
)
def test_a_malformed_graph_skill_id_is_refused_like_an_unknown_one(
    client: TestClient, skill_id: str
) -> None:
    create_developer(client)

    response = add_graph_skill(client, skill_id)

    assert response.status_code == 422
    assert "not in the skill graph" in response.text
    assert 'data-skill-id="' not in client.get("/profile").text


def add_custom_skill(client: TestClient, name: str, level: str = "Beginner", years: str = "1"):
    return client.post(
        "/profile/custom-skills",
        data={"name": name, "level": level, "years": years},
        headers=HTMX,
    )


def test_adding_a_custom_skill_stores_it_with_level_and_years(client: TestClient) -> None:
    create_developer(client)

    response = add_custom_skill(client, "Rust", "Beginner", "1")

    assert response.status_code == 200
    assert "Rust" in response.text
    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    for shown in ('data-level="Beginner"', 'data-years="1"', 'data-source="manual"'):
        assert shown in row


@pytest.mark.parametrize(
    ("first", "again"), [("Rust", " rust "), ("Rust", " RUST "), ("Ärlang", "ärlang")]
)
def test_adding_the_same_custom_skill_twice_updates_it(
    client: TestClient, settings: Settings, first: str, again: str
) -> None:
    create_developer(client)
    add_custom_skill(client, first, "Beginner", "0.5")

    add_custom_skill(client, again, "Intermediate", "2")

    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    assert 'data-level="Intermediate"' in row
    with Session(create_engine(settings.database_url)) as session:
        assert len(session.exec(select(CustomSkill)).all()) == 2  # and the baseline


def test_a_custom_skill_created_by_a_concurrent_request_is_reused(
    client: TestClient, settings: Settings
) -> None:
    """Another request of theirs stores "RUST" between our lookup and our insert: no 500, one
    row."""
    create_developer(client)
    engine: Engine = cast(FastAPI, client.app).state.engine
    raced: list[str] = []

    def concurrent_insert(
        _conn: Connection, cursor: DBAPICursor, statement: str, *_args: object
    ) -> None:
        if statement.startswith("INSERT INTO custom_skills") and not raced:
            raced.append(statement)
            cursor.execute(
                "INSERT INTO custom_skills (developer_id, name, name_key)"
                " VALUES (1, 'RUST', 'rust')"
            )

    event.listen(engine, "before_cursor_execute", concurrent_insert)
    try:
        response = add_custom_skill(client, "Rust", "Advanced", "3")
    finally:
        event.remove(engine, "before_cursor_execute", concurrent_insert)

    assert raced
    assert response.status_code == 200
    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    assert 'data-level="Advanced"' in row
    with Session(create_engine(settings.database_url)) as session:
        assert [skill.name for skill in session.exec(select(CustomSkill))] == [
            BASELINE_SKILL_NAME,
            "RUST",
        ]


@pytest.mark.skipif(SERVER is not None, reason="the trigger is SQLite's")
def test_a_custom_skill_that_was_skipped_without_a_twin_is_an_error(client: TestClient) -> None:
    """ON CONFLICT DO NOTHING also skips a clash on the id; a trigger stands in for one."""
    create_developer(client)
    with cast(FastAPI, client.app).state.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TRIGGER skipped BEFORE INSERT ON custom_skills"
                " BEGIN SELECT RAISE(IGNORE); END"
            )
        )

    with pytest.raises(RuntimeError, match="not stored"):
        add_custom_skill(client, "Rust")


@pytest.mark.parametrize("name", ["Next.js", "next.js", "  PYTHON ", FULL_WIDTH_PYTHON])
def test_a_custom_skill_named_like_a_graph_skill_is_refused(client: TestClient, name: str) -> None:
    create_developer(client)

    response = add_custom_skill(client, name)

    assert response.status_code == 422
    assert "is in the skill graph" in response.text
    assert 'data-custom="true"' not in client.get("/profile").text


def test_a_custom_skill_needs_a_name(client: TestClient) -> None:
    create_developer(client)

    response = add_custom_skill(client, "   ")

    assert response.status_code == 422
    assert "name" in response.text.lower()


@pytest.mark.parametrize(
    ("level", "years", "message"),
    [
        ("Guru", "2", "Choose a level"),
        ("", "2", "Choose a level"),
    ],
    ids=["unknown-level", "no-level"],
)
def test_an_invalid_level_is_refused_with_a_message(
    client: TestClient, level: str, years: str, message: str
) -> None:
    create_developer(client)

    graph_response = add_graph_skill(client, NEXT_JS, level, years)
    custom_response = add_custom_skill(client, "Rust", level, years)

    for response in (graph_response, custom_response):
        assert response.status_code == 422
        assert message in response.text
    assert "No skills yet" in client.get("/profile").text


WHOLE_NUMBER_MESSAGE = "Years of experience must be a whole number from 0 to 50."
NOT_WHOLE_YEARS = ["1.5", "1e1", "-1", "51", "abc", "", "1.0", " 3", "\u0663"]


@pytest.mark.parametrize("years", NOT_WHOLE_YEARS)
def test_years_that_are_not_a_whole_number_from_0_to_50_are_refused_and_nothing_is_stored(
    client: TestClient, years: str
) -> None:
    create_developer(client)
    row_id = profile_skill_id(add_graph_skill(client, NEXT_JS, "Beginner", "1").text, "data-level")

    responses = [
        add_graph_skill(client, 75, "Expert", years),
        add_custom_skill(client, "Rust", "Expert", years),
        client.put(
            f"/profile/skills/{row_id}", data={"level": "Expert", "years": years}, headers=HTMX
        ),
        confirm_detected(client, "Expert", years, skill_id="430"),
        confirm_detected(client, "Expert", years, custom_name="Elixir"),
    ]

    for response in responses:
        assert response.status_code == 422
        assert WHOLE_NUMBER_MESSAGE in response.text
    page = client.get("/profile").text
    assert page.count("<tr ") == 1  # only the first skill; no add or confirm stored
    row = profile_row(page, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Beginner"' in row and 'data-years="1"' in row


@pytest.mark.parametrize("years", ["0", "3", "50"])
def test_whole_years_from_0_to_50_are_stored_as_given(client: TestClient, years: str) -> None:
    create_developer(client)

    assert add_graph_skill(client, NEXT_JS, "Expert", years).status_code == 200

    row = profile_row(client.get("/profile").text, f'data-skill-id="{NEXT_JS}"')
    assert f'data-years="{years}"' in row


def profile_skill_id(page: str, marker: str) -> int:
    """The id of the profile row carrying `marker`, as the edit and remove controls use it."""
    row = profile_row(page, marker)
    return int(row.split('id="profile-skill-', 1)[1].split('"', 1)[0])


def test_editing_a_skill_updates_it_in_place_and_persists(client: TestClient) -> None:
    create_developer(client)
    page = add_graph_skill(client, NEXT_JS, "Beginner", "1").text
    row_id = profile_skill_id(page, f'data-skill-id="{NEXT_JS}"')

    response = client.put(
        f"/profile/skills/{row_id}", data={"level": "Expert", "years": "4"}, headers=HTMX
    )

    assert response.status_code == 200
    assert "<html" not in response.text
    row = profile_row(client.get("/profile").text, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Expert"' in row
    assert 'data-years="4"' in row


def test_editing_a_custom_skill_with_invalid_years_is_refused(client: TestClient) -> None:
    create_developer(client)
    page = add_custom_skill(client, "Elixir", "Beginner", "1").text
    row_id = profile_skill_id(page, 'data-custom="true"')

    response = client.put(
        f"/profile/skills/{row_id}", data={"level": "Expert", "years": "51"}, headers=HTMX
    )

    assert response.status_code == 422
    assert WHOLE_NUMBER_MESSAGE in response.text
    assert 'data-years="1"' in profile_row(client.get("/profile").text, 'data-custom="true"')


def test_removing_a_skill_takes_it_out_of_the_list_and_persists(client: TestClient) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust")
    page = add_graph_skill(client, NEXT_JS).text
    row_id = profile_skill_id(page, f'data-skill-id="{NEXT_JS}"')

    response = client.delete(f"/profile/skills/{row_id}", headers=HTMX)

    assert response.status_code == 200
    assert "<html" not in response.text
    assert f'data-skill-id="{NEXT_JS}"' not in response.text
    page = client.get("/profile").text
    assert f'data-skill-id="{NEXT_JS}"' not in page
    assert 'data-custom="true"' in page


def test_a_developer_cannot_see_or_change_another_developers_skills(client: TestClient) -> None:
    create_developer(client, "Ada Example", "ada@example.com")
    page = add_graph_skill(client, NEXT_JS, "Advanced", "3").text
    adas_row = profile_skill_id(page, f'data-skill-id="{NEXT_JS}"')
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")

    assert f'data-skill-id="{NEXT_JS}"' not in client.get("/profile").text
    edit = client.put(
        f"/profile/skills/{adas_row}", data={"level": "Beginner", "years": "0"}, headers=HTMX
    )
    remove = client.delete(f"/profile/skills/{adas_row}", headers=HTMX)

    assert edit.status_code == 404
    assert remove.status_code == 404
    client.cookies.clear()
    client.post("/developers/1/select")
    row = profile_row(client.get("/profile").text, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Advanced"' in row


def test_the_skill_profile_without_a_session_goes_back_to_the_picker(client: TestClient) -> None:
    response = client.get("/profile", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.post("/profile/skills", data={}, follow_redirects=False).status_code == 303


def test_a_session_for_a_deleted_developer_falls_back_to_the_picker(
    client: TestClient, settings: Settings
) -> None:
    create_developer(client)
    with Session(create_engine(settings.database_url)) as session:
        session.exec(delete(Developer))
        session.commit()

    response = client.get("/")

    assert response.status_code == 200
    assert "New profile" in response.text


def test_the_session_cookie_is_signed_with_the_secret_from_settings(
    client: TestClient, settings: Settings
) -> None:
    create_developer(client)
    cookie = client.cookies["session"]
    assert FAKE_SESSION_KEY not in cookie

    forged = TestClient(
        create_app(settings.model_copy(update={"session_secret": None})), base_url=LOCAL_URL
    )
    with forged:
        forged.cookies.set("session", cookie)
        response = forged.get("/", follow_redirects=False)

    assert response.status_code == 200  # a cookie signed with another key is ignored
    assert "New profile" in response.text


def test_no_secret_value_is_stored_in_the_database(client: TestClient, settings: Settings) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust")

    stored = str(stored_rows(create_engine(settings.database_url)))
    assert "Rust" in stored
    assert FAKE_SESSION_KEY not in stored


# --- Import from GitHub: detected skills the developer confirms ------------------------------


def pushed(day: str) -> datetime:
    return datetime.fromisoformat(day).replace(tzinfo=UTC)


DEMO_REPOS = [
    Repo(
        name="shop-api",
        pushed_at=pushed("2025-06-01"),
        languages={"Python": 9_000, "Rust": 1_000},
        topics=("fastapi",),
        files={"pyproject.toml": '[project]\ndependencies = ["fastapi"]', "Dockerfile": ""},
    ),
    Repo(
        name="data-notebooks",
        pushed_at=pushed("2023-12-01"),
        languages={"Python": 5_000},
        topics=(),
        files={},
    ),
]
PYTHON = 75


def import_github(client: TestClient, username: str = "dev-example"):
    return client.post("/profile/github-import", data={"username": username}, headers=HTMX)


def detected_item(page: str, marker: str) -> str:
    """The detected skill entry (opening tag up to its end) carrying `marker`."""
    items = [item for item in page.split('<li class="detected-skill"')[1:] if marker in item]
    assert len(items) == 1, f"expected one detected skill with {marker}, found {len(items)}"
    return items[0]


def test_importing_a_username_lists_detected_skills_with_evidence_level_and_years(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    response = import_github(client)

    assert response.status_code == 200
    assert "<html" not in response.text
    assert fake_github.usernames == ["dev-example"]
    python = detected_item(response.text, f'data-skill-id="{PYTHON}"')
    assert "shop-api: language, Python, 90% of bytes" in python
    assert "data-notebooks: language, Python, 100% of bytes" in python
    assert 'data-level="Intermediate"' in python  # 2 repos
    assert 'data-years="1"' in python  # Dec 2023 → Jun 2025: 1.5 years, dropped to 1
    fastapi = detected_item(response.text, "FastAPI")
    assert "shop-api: dependency, pyproject.toml depends on fastapi" in fastapi
    assert "shop-api: topic, fastapi" in fastapi
    assert 'data-level="Beginner"' in fastapi
    assert 'data-years="0"' in fastapi
    assert 'data-custom-name="Rust"' in response.text


def test_detected_skills_show_their_clues_not_evidence(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    """A clue is a hint, never proof: "evidence" is kept for checkpoints."""
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    detected = import_github(client).text

    assert 'aria-label="Clues"' in detected_item(detected, "FastAPI")
    assert "evidence" not in detected.lower()


class DetectedForm(HTMLParser):
    """The detected skills form as a browser reads it: its attributes, its buttons, and
    every field it would send, each checkbox with its ticked state."""

    def __init__(self) -> None:
        super().__init__()
        self.form: dict[str, str | None] = {}
        self.buttons: list[tuple[dict[str, str | None], str]] = []
        self.hidden: list[tuple[str, str]] = []
        self.ticked: dict[str, bool] = {}  # checkbox value -> ticked
        self.choices: dict[str, dict[str, bool]] = {}  # radio name -> {value: checked}
        self.fields: list[list[str]] = []  # [name, value] of each level select / years input
        self._in_form = False
        self._button: dict[str, str | None] | None = None
        self._text = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "form" and found.get("action") == CONFIRM_SELECTED:
            self.form, self._in_form = found, True
        if not self._in_form:
            return
        name, value = found.get("name") or "", found.get("value") or ""
        if tag == "button":
            self._button, self._text = found, ""
        elif tag == "input" and found.get("type") == "hidden":
            self.hidden.append((name, value))
        elif tag == "input" and found.get("type") == "checkbox" and name == "selected":
            self.ticked[value] = "checked" in found
        elif tag == "input" and found.get("type") == "radio":
            self.choices.setdefault(name, {})[value] = "checked" in found
        elif tag == "input" and name == "years":
            self.fields.append([name, value])
        elif tag == "select":
            self.fields.append([name, ""])
        elif tag == "option" and "selected" in found:
            self.fields[-1][1] = "<selected>"

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text += data
        elif self.fields and self.fields[-1][1] == "<selected>":
            self.fields[-1][1] = data

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._button is not None:
            self.buttons.append((self._button, self._text.strip()))
            self._button = None
        if tag == "form":
            self._in_form = False


CONFIRM_SELECTED = "/profile/github-import/confirm-selected"


def detected_form(page: str) -> DetectedForm:
    parser = DetectedForm()
    parser.feed(page)
    assert parser.form, "no detected skills form"
    return parser


def test_detected_skills_arrive_ticked_except_those_already_in_the_profile(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS

    page = import_github(client).text

    form = detected_form(page)
    assert form.ticked == {  # Python is in the profile: no tick, see "Keep mine"
        "id:430": True,
        "id:13": True,
        "custom:Rust": True,
    }
    assert "Confirm" not in page and "Reject" not in page  # no per-row buttons
    fastapi = detected_item(page, "FastAPI")
    assert "<option selected>Beginner</option>" in fastapi
    assert 'name="years"' in fastapi and 'value="0"' in fastapi


def test_one_add_button_above_and_below_the_list_posts_the_whole_form(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    page = import_github(client).text

    form = detected_form(page)
    assert form.form["method"] == "post"
    assert form.form["hx-post"] == CONFIRM_SELECTED
    adds = [text for attrs, text in form.buttons if attrs.get("type") == "submit"]
    assert adds == ["Add the selected skills"] * 2  # the label without JS
    first_add = page.index("Add the selected skills")
    assert first_add < page.index('<li class="detected-skill"')
    assert page.rindex("Add the selected skills") > page.rindex('<li class="detected-skill"')
    assert '/static/js/detected-skills.js" defer>' in client.get("/profile").text


def test_the_add_button_shows_no_count_when_nothing_is_ticked_or_picked(
    client: TestClient,
) -> None:
    """#247: with JS the label counts the ticked new skills plus the existing ones set to
    "Use suggested" (both are added); at zero it falls back to the label without JS."""
    script = client.get("/static/js/detected-skills.js")
    assert script.status_code == 200
    source = script.text

    assert '"Add the selected skills"' in source  # the zero-count label
    assert '[value="suggested"]:checked' in source  # "Use suggested" counts too
    assert '.type === "radio"' in source  # and changing a radio updates the count


def test_a_submit_with_nothing_ticked_changes_nothing_and_says_so(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text
    before = client.get("/profile").text.count('data-skill-id="')

    response = submit_detected(client, page, untick=tuple(detected_form(page).ticked))

    assert response.status_code == 422
    assert "Select at least one skill" in response.text
    assert client.get("/profile").text.count('data-skill-id="') == before


def submit_detected(
    client: TestClient,
    page: str,
    untick: tuple[str, ...] = (),
    edits: dict[str, tuple[str, str]] | None = None,
    *,
    use_suggested: tuple[str, ...] = (),
    htmx: bool = True,
):
    """Post the detected skills form of `page` as a browser would, after unticking the rows
    keyed in `untick`, setting the (level, years) of those in `edits`, and picking
    "Use suggested" for the existing skills keyed in `use_suggested`. Without `htmx`
    it is a plain form post: the token travels in its hidden field, not a header."""
    form = detected_form(page)
    keys = [value for name, value in form.hidden if name == "key"]
    levels = [value for name, value in form.fields if name == "level"]
    years = [value for name, value in form.fields if name == "years"]
    for key, (level, year) in (edits or {}).items():
        levels[keys.index(key)], years[keys.index(key)] = level, year
    selected = [key for key, ticked in form.ticked.items() if ticked and key not in untick]
    data = {
        **dict(pair for pair in form.hidden if pair[0] != "key"),
        "key": keys,
        "level": levels,
        "years": years,
        "selected": selected,
    }
    for name, values in form.choices.items():
        key = name.removeprefix("choice:")
        data[name] = (
            "suggested"
            if key in use_suggested
            else next(value for value, checked in values.items() if checked)
        )
    if htmx:
        return client.post(str(form.form["hx-post"]), data=data, headers=HTMX)
    plain = cast(CsrfTestClient, client)
    plain.send_token = False
    try:
        return client.post(str(form.form["action"]), data=data, follow_redirects=False)
    finally:
        plain.send_token = True


def path_version_count(client: TestClient) -> int:
    with Session(cast(FastAPI, client.app).state.engine) as session:
        return len(session.exec(select(PathVersion)).all())


def open_roadmap(client: TestClient) -> None:
    response = client.post(
        "/roadmaps",
        data={"template_id": "python-backend", "hours_per_week": "10", "preferred_format": ""},
    )
    assert response.status_code == 200


DOCKER = 13
FASTAPI = 430


def test_the_add_buttons_show_they_are_working_and_send_one_request(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    page = import_github(client).text

    form = detected_form(page).form
    assert form["hx-sync"] == "this:drop"
    assert form["hx-disabled-elt"] == "#detected-skills button"
    assert form["hx-indicator"] == "#detected-skills [data-busy]"
    for button in re.findall(r"<button [^>]*data-add-selected[^>]*>", page):
        assert busy_text(page, button) == "Adding your skills…"


def test_one_add_click_adds_every_ticked_row_as_edited_and_makes_one_path_version(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    open_roadmap(client)
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text
    versions = path_version_count(client)

    response = submit_detected(
        client, page, untick=(f"id:{DOCKER}",), edits={f"id:{FASTAPI}": ("Advanced", "3")}
    )

    assert response.status_code == 200
    assert "3 skills added to your profile" in response.text
    assert response.text.startswith('<section id="detected-skills"')  # replaces the list
    assert 'class="detected-skill"' not in response.text
    profile = client.get("/profile").text
    fastapi = profile_row(profile, f'data-skill-id="{FASTAPI}"')
    assert 'data-level="Advanced"' in fastapi and 'data-years="3"' in fastapi
    assert 'data-source="github"' in profile_row(profile, f'data-skill-id="{PYTHON}"')
    assert 'data-source="github"' in profile_row(profile, 'data-custom="true"')  # Rust
    assert f'data-skill-id="{DOCKER}"' not in profile  # unticked: left out
    assert path_version_count(client) == versions + 1


def test_without_js_the_add_form_posts_and_works_the_same(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    open_roadmap(client)
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text
    versions = path_version_count(client)

    response = submit_detected(
        client,
        page,
        untick=(f"id:{DOCKER}",),
        edits={f"id:{FASTAPI}": ("Advanced", "3")},
        htmx=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/profile#skill-list"
    profile = client.get("/profile").text
    fastapi = profile_row(profile, f'data-skill-id="{FASTAPI}"')
    assert 'data-level="Advanced"' in fastapi and 'data-source="github"' in fastapi
    assert f'data-skill-id="{DOCKER}"' not in profile
    assert path_version_count(client) == versions + 1


def test_without_js_a_refused_add_shows_the_profile_page_with_the_reason(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text

    response = submit_detected(
        client, page, edits={f"id:{FASTAPI}": ("Advanced", "51")}, htmx=False
    )

    assert response.status_code == 422
    assert "<html" in response.text
    assert f"FastAPI: {WHOLE_NUMBER_MESSAGE}" in response.text
    assert "No skills yet" in response.text  # nothing stored


def test_another_request_can_write_while_github_is_scanned(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    engine = cast(FastAPI, client.app).state.engine
    held: list[int] = []

    def write_meanwhile() -> None:
        write_at_once(engine)  # fails with "database is locked" if a write is open
        held.append(engine.pool.checkedout())

    fake_github.meanwhile = write_meanwhile

    response = import_github(client)

    assert response.status_code == 200
    assert held == [0]  # no pooled connection kept during the scan either


def confirm_detected(
    client: TestClient, level: str, years: str, *, skill_id: str = "", custom_name: str = ""
):
    """Add one detected skill, ticked alone, as the Add button posts it."""
    key = f"id:{skill_id}" if skill_id else f"custom:{custom_name}"
    return client.post(
        CONFIRM_SELECTED,
        data={"key": key, "level": level, "years": years, "selected": key},
        headers=HTMX,
    )


def test_importing_writes_nothing_until_a_detected_skill_is_confirmed(
    client: TestClient, fake_github: FakeGitHub, settings: Settings
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS

    import_github(client)

    assert "No skills yet" in client.get("/profile").text
    stored = str(stored_rows(create_engine(settings.database_url)))
    for from_github in ("shop-api", "dev-example", "Rust", "pyproject"):
        assert from_github not in stored


def test_confirming_a_detected_skill_adds_it_with_the_edited_level_and_github_source(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    import_github(client)

    response = confirm_detected(client, "Advanced", "3", skill_id=str(PYTHON))

    assert response.status_code == 200
    assert "1 skill added to your profile." in response.text
    row = profile_row(client.get("/profile").text, f'data-skill-id="{PYTHON}"')
    for shown in ('data-level="Advanced"', 'data-years="3"', 'data-source="github"'):
        assert shown in row


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
def test_one_import_adds_at_most_the_maximum_of_ticked_skills(
    client: TestClient, headers: dict[str, str]
) -> None:
    create_developer(client)

    def confirm(ticked: int) -> httpx2.Response:
        keys = [f"custom:Skill {n}" for n in range(MAX_CONFIRMED_SKILLS + 1)]
        ratings = {"level": ["Beginner"] * len(keys), "years": ["1"] * len(keys)}
        return client.post(
            CONFIRM_SELECTED,
            data={"key": keys, **ratings, "selected": keys[:ticked]},
            headers=headers,
        )

    refused = confirm(MAX_CONFIRMED_SKILLS + 1)

    assert refused.status_code == 422
    assert f"at most {MAX_CONFIRMED_SKILLS} skills at once" in refused.text
    assert "No skills yet" in client.get("/profile").text
    assert confirm(MAX_CONFIRMED_SKILLS).status_code == 200
    assert f"Skill {MAX_CONFIRMED_SKILLS - 1}" in client.get("/profile").text


def test_adding_an_imported_skill_again_by_hand_updates_it_and_keeps_its_source(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    """`source` is who first added the skill: it never changes after creation (#28)."""
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    import_github(client)
    confirm_detected(client, "Beginner", "1", skill_id=str(PYTHON))
    confirm_detected(client, "Beginner", "0", custom_name="Rust")

    add_graph_skill(client, PYTHON, "Advanced", "5")
    add_custom_skill(client, "Rust", "Intermediate", "2")

    profile = client.get("/profile").text
    python = profile_row(profile, f'data-skill-id="{PYTHON}"')
    for shown in ('data-level="Advanced"', 'data-years="5"', 'data-source="github"'):
        assert shown in python
    rust = profile_row(profile, 'data-custom="true"')
    assert 'data-level="Intermediate"' in rust and 'data-source="github"' in rust


def test_confirming_a_detected_custom_skill_adds_it_as_a_custom_skill(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    import_github(client)

    confirm_detected(client, "Beginner", "0", custom_name="Rust")

    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    assert 'data-source="github"' in row


@pytest.mark.parametrize(
    ("skill", "years", "message"),
    [
        ({"skill_id": "999999"}, "1", "not in the skill graph"),
        ({"skill_id": "²"}, "1", "not in the skill graph"),
        ({"custom_name": "Python"}, "1", "is in the skill graph"),
        ({"skill_id": str(PYTHON)}, "51", "whole number from 0 to 50"),
    ],
    ids=["unknown-skill", "malformed-skill-id", "custom-named-like-graph", "too-many-years"],
)
def test_a_refused_confirmation_keeps_the_detected_skill_and_stores_nothing(
    client: TestClient, skill: dict[str, str], years: str, message: str
) -> None:
    create_developer(client)

    response = confirm_detected(client, "Beginner", years, **skill)

    assert response.status_code == 422
    assert response.headers["HX-Reswap"] == "none"  # the detected entry stays editable
    assert message in response.text
    assert "No skills yet" in client.get("/profile").text


def test_bulk_confirm_skips_a_detected_skill_already_in_the_profile(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    """Even posted as ticked, an existing skill is skipped: only new skills are added."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS
    import_github(client)

    response = client.post(
        CONFIRM_SELECTED,
        data={
            "key": [f"id:{PYTHON}", f"id:{DOCKER}"],
            "level": ["Intermediate", "Beginner"],
            "years": ["2", "1"],
            "selected": [f"id:{PYTHON}", f"id:{DOCKER}"],
        },
        headers=HTMX,
    )

    assert "1 skill added to your profile." in response.text
    profile = client.get("/profile").text
    python = profile_row(profile, f'data-skill-id="{PYTHON}"')
    for shown in ('data-level="Expert"', 'data-years="8"', 'data-source="manual"'):
        assert shown in python
    assert 'data-source="github"' in profile_row(profile, f'data-skill-id="{DOCKER}"')


def test_bulk_confirm_with_only_existing_skills_ticked_changes_nothing(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS
    import_github(client)

    response = confirm_detected(client, "Intermediate", "2", skill_id=str(PYTHON))

    assert response.status_code == 422
    assert "Select at least one skill" in response.text
    row = profile_row(client.get("/profile").text, f'data-skill-id="{PYTHON}"')
    assert 'data-level="Expert"' in row and 'data-source="manual"' in row


def test_a_detected_custom_skill_matches_the_profile_by_its_normalised_name(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_custom_skill(client, FULL_WIDTH_RUST, "Advanced", "4")
    fake_github.repos = DEMO_REPOS

    page = import_github(client).text

    assert "already in profile" in detected_item(page, 'data-custom-name="Rust"')
    confirm_detected(client, "Beginner", "0", custom_name="Rust")
    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    assert 'data-level="Advanced"' in row and 'data-source="manual"' in row


def test_a_detected_skill_in_the_profile_shows_mine_and_suggested_side_by_side(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS

    page = import_github(client).text

    python = detected_item(page, f'data-skill-id="{PYTHON}"')
    assert "already in profile" in python
    assert 'data-mine="Expert, 8 years"' in python
    assert "<option selected>Intermediate</option>" in python  # the suggested level
    assert detected_form(page).choices == {
        f"choice:id:{PYTHON}": {"mine": True, "suggested": False}  # Keep mine by default
    }
    assert "Keep mine" in python and "Use suggested" in python
    fastapi = detected_item(page, "FastAPI")
    assert "already in profile" not in fastapi and "Keep mine" not in fastapi


@pytest.mark.parametrize("htmx", [True, False], ids=["htmx", "no-js"])
def test_keep_mine_by_default_leaves_an_existing_skill_unchanged(
    client: TestClient, fake_github: FakeGitHub, htmx: bool
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text

    response = submit_detected(client, page, htmx=htmx)

    assert response.status_code == (200 if htmx else 303)
    profile = client.get("/profile").text
    python = profile_row(profile, f'data-skill-id="{PYTHON}"')
    for shown in ('data-level="Expert"', 'data-years="8"', 'data-source="manual"'):
        assert shown in python
    assert 'data-source="github"' in profile_row(profile, f'data-skill-id="{FASTAPI}"')


@pytest.mark.parametrize("htmx", [True, False], ids=["htmx", "no-js"])
def test_use_suggested_replaces_level_and_years_and_keeps_the_source(
    client: TestClient, fake_github: FakeGitHub, htmx: bool
) -> None:
    create_developer(client)
    add_graph_skill(client, PYTHON, "Expert", "8")
    add_custom_skill(client, "Rust", "Advanced", "4")
    fake_github.repos = DEMO_REPOS
    page = import_github(client).text

    response = submit_detected(
        client,
        page,
        untick=(f"id:{FASTAPI}", f"id:{DOCKER}"),
        edits={"custom:Rust": ("Intermediate", "2")},
        use_suggested=(f"id:{PYTHON}", "custom:Rust"),
        htmx=htmx,
    )

    assert response.status_code == (200 if htmx else 303)
    if htmx:
        assert "2 skills updated with the suggested values." in response.text
    profile = client.get("/profile").text
    python = profile_row(profile, f'data-skill-id="{PYTHON}"')
    for shown in ('data-level="Intermediate"', 'data-years="1"', 'data-source="manual"'):
        assert shown in python
    rust = profile_row(profile, 'data-custom="true"')
    for shown in ('data-level="Intermediate"', 'data-years="2"', 'data-source="manual"'):
        assert shown in rust
    assert f'data-skill-id="{FASTAPI}"' not in profile


def test_use_suggested_for_a_skill_not_in_the_profile_adds_nothing(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    """Only "Add" creates a skill: a stray "Use suggested" is ignored."""
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    import_github(client)

    response = client.post(
        CONFIRM_SELECTED,
        data={
            "key": f"id:{PYTHON}",
            "level": "Beginner",
            "years": "1",
            f"choice:id:{PYTHON}": "suggested",
        },
        headers=HTMX,
    )

    assert response.status_code == 422
    assert "No skills yet" in client.get("/profile").text


@pytest.mark.parametrize(
    ("cause", "message"),
    [
        (FailureCause.NOT_FOUND, "No public GitHub user has that username"),
        (FailureCause.RATE_LIMIT, "GitHub is limiting requests"),
        (FailureCause.TIMEOUT, "GitHub took too long to answer"),
        (FailureCause.SERVER_ERROR, "GitHub had an error on its side"),
        (FailureCause.OTHER, "GitHub could not be reached"),
    ],
    ids=["unknown-user-404", "rate-limited-403-429", "timeout", "server-error", "other"],
)
def test_a_github_failure_shows_a_friendly_message_and_manual_entry_still_works(
    client: TestClient, fake_github: FakeGitHub, cause: FailureCause, message: str
) -> None:
    create_developer(client)
    fake_github.error = GitHubError(cause)

    response = import_github(client)

    assert response.status_code == 200
    assert message in response.text
    assert "add your skills by hand" in response.text
    assert 'class="detected-skill"' not in response.text
    assert add_graph_skill(client, PYTHON, "Beginner", "1").status_code == 200
    assert 'data-source="manual"' in profile_row(client.get("/profile").text, 'data-skill-id="75"')


@pytest.mark.parametrize("username", ["", "-dev", "dev_example", "../../rate_limit", "a" * 40])
def test_an_invalid_username_is_refused_before_any_request_to_github(
    client: TestClient, fake_github: FakeGitHub, username: str
) -> None:
    create_developer(client)

    response = import_github(client, username)

    assert response.status_code == 422
    assert "valid GitHub username" in response.text
    assert fake_github.usernames == []


def test_a_partial_import_says_why_some_repos_could_not_be_read(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = DEMO_REPOS
    fake_github.failures = (FailureCause.TIMEOUT, FailureCause.NOT_FOUND)

    response = import_github(client)

    assert response.status_code == 200
    total = len(DEMO_REPOS) + 2
    assert f"2 of {total} repositories could not be read" in response.text
    assert "not found on GitHub (1); GitHub took too long to answer (1)" in response.text
    assert "limit" not in detected_notice(response.text)
    detected_item(response.text, f'data-skill-id="{PYTHON}"')


def detected_notice(page: str) -> str:
    """The first status or alert message of the import result."""
    match = re.search(r'<p[^>]*role="(?:status|alert)">([^<]*)</p>', page)
    assert match is not None
    return match[1]


def test_an_import_that_reads_no_repo_gives_the_cause_and_not_a_lack_of_skills(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.failures = (FailureCause.SERVER_ERROR,)

    page = import_github(client).text

    assert "No repository could be read: GitHub had an error on its side." in page
    assert "No skills could be detected" not in page


def test_a_partial_import_without_any_skill_still_gives_the_cause(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)
    fake_github.repos = [
        Repo(name="notes", pushed_at=pushed("2025-01-01"), languages={}, topics=(), files={})
    ]
    fake_github.failures = (FailureCause.TIMEOUT,)

    page = import_github(client).text

    assert "1 of 2 repositories could not be read" in page
    assert "No skills could be detected" in page


@pytest.mark.parametrize("has_token", [True, False])
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "partial"])
def test_a_rate_limited_import_suggests_a_token_only_when_none_is_set(
    client: TestClient, fake_github: FakeGitHub, refused: bool, has_token: bool
) -> None:
    create_developer(client)
    fake_github.has_token = has_token
    if refused:
        fake_github.error = GitHubError(FailureCause.RATE_LIMIT)
    else:
        fake_github.repos = DEMO_REPOS
        fake_github.failures = (FailureCause.RATE_LIMIT,)

    page = import_github(client).text

    assert "GitHub is limiting requests" in page
    assert ("setting GITHUB_TOKEN" in page) is not has_token


def test_a_user_without_usable_public_repos_is_told_so(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    create_developer(client)

    response = import_github(client)

    assert response.status_code == 200
    assert "No skills could be detected" in response.text


def test_the_skill_profile_page_offers_an_import_from_a_public_github_username(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    assert "Import from GitHub" in page
    assert 'hx-post="/profile/github-import"' in page
    assert 'name="username"' in page
    assert 'id="detected-skills"' in page
    assert "No skills could be detected" not in page  # nothing imported yet
    own_token = page.lower().replace("csrf-token", "").replace("csrf_token", "")
    assert "token" not in own_token  # public data only, no sign-in (the CSRF token aside)


def test_every_years_input_takes_whole_numbers(client: TestClient, fake_github: FakeGitHub) -> None:
    create_developer(client)
    add_graph_skill(client, NEXT_JS, "Beginner", "1")
    fake_github.repos = DEMO_REPOS
    import_github(client)

    page = client.get("/profile").text
    detected = import_github(client).text

    inputs = [
        tag.split(">", 1)[0]
        for html in (page, detected)
        for tag in html.split("<input ")[1:]
        if 'name="years"' in tag.split(">", 1)[0]
    ]
    assert len(inputs) >= 3  # add form, table row, detected skills
    for tag in inputs:
        assert 'step="1"' in tag and 'inputmode="numeric"' in tag


ANTHROPIC = ModelChoice(provider="anthropic", model="claude-haiku-5-5")
OPENAI = ModelChoice(provider="openai", model="gpt-x")


def stored_preferred_model(client: TestClient) -> str | None:
    engine: Engine = cast(FastAPI, client.app).state.engine
    with Session(engine) as session:
        return session.exec(select(Developer)).one().preferred_model


def test_the_model_picker_lists_only_the_configured_models_and_saves_a_choice(
    client: TestClient,
) -> None:
    use_chat_models(client, FakeChatModel(), FakeChatModel(), choices=(ANTHROPIC, OPENAI))
    create_developer(client)

    page = client.get("/profile").text
    saved = client.post(
        "/profile/preferred-model", data={"preferred_model": "openai:gpt-x"}, headers=HTMX
    )

    assert "Default order" in page
    assert 'value="anthropic:claude-haiku-5-5"' in page and "Anthropic · claude-haiku-5-5" in page
    assert 'value="openai:gpt-x"' in page
    assert "ollama" not in page.lower()  # not configured: not offered
    assert saved.status_code == 200
    assert stored_preferred_model(client) == "openai:gpt-x"
    assert '<option value="openai:gpt-x" selected>' in client.get("/profile").text


def test_the_model_picker_lists_a_model_the_fallbacks_repeat_once(client: TestClient) -> None:
    use_chat_models(
        client,
        FakeChatModel(),
        FakeChatModel(),
        FakeChatModel(),
        choices=(OPENAI, ANTHROPIC, OPENAI),  # LLM_FALLBACKS repeats the main model
    )
    create_developer(client)

    page = client.get("/profile").text

    picker = re.search(r'<form id="model-picker".*?</form>', page, re.DOTALL)
    assert picker is not None
    assert re.findall(r'<option value="([^"]*)"', picker[0]) == [
        "",
        "openai:gpt-x",
        "anthropic:claude-haiku-5-5",
    ]


def test_the_default_order_choice_clears_the_preferred_model(client: TestClient) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)
    client.post("/profile/preferred-model", data={"preferred_model": "openai:gpt-x"})

    client.post("/profile/preferred-model", data={"preferred_model": ""})

    assert stored_preferred_model(client) is None


def test_a_plain_form_post_stores_the_model_and_redirects_to_the_picker(
    client: TestClient,
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    saved = client.post(
        "/profile/preferred-model", data={"preferred_model": "openai:gpt-x"}, follow_redirects=False
    )

    assert saved.status_code == 303
    assert saved.headers["location"] == "/profile?open=model#model-picker"
    assert stored_preferred_model(client) == "openai:gpt-x"


def test_an_unknown_model_without_htmx_answers_422_with_the_full_page_and_the_error(
    client: TestClient,
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    refused = client.post("/profile/preferred-model", data={"preferred_model": "garbage"})

    assert refused.status_code == 422
    assert refused.text.count(UNKNOWN_MODEL) == 1  # once, in the picker only
    picker = re.search(r'<form id="model-picker".*?</form>', refused.text, re.DOTALL)
    assert picker is not None and UNKNOWN_MODEL in picker.group(0)
    assert "<h1" in refused.text and "Skill profile" in refused.text  # the whole page
    assert 'id="model-picker"' in refused.text
    assert stored_preferred_model(client) is None


def test_the_model_picker_is_a_plain_form_with_a_token_and_a_submit_button(
    bare_client: CsrfTestClient,
) -> None:
    use_chat_models(bare_client, FakeChatModel(), choices=(OPENAI,))
    token = TOKEN_META.search(bare_client.get("/").text)
    assert token is not None
    bare_client.post(
        "/developers",
        data={"display_name": "Ada", "email": "ada@example.com", "csrf_token": token.group(1)},
    )
    page = bare_client.get("/profile").text
    form = re.search(r'<form id="model-picker".*?</form>', page, re.DOTALL)
    assert form is not None
    picker = form.group(0)

    assert 'action="/profile/preferred-model"' in picker and 'method="post"' in picker
    assert '<button type="submit"' in picker
    assert 'hx-trigger="change, submit"' in picker  # the button swaps the picker with JS on
    saved = bare_client.post(
        "/profile/preferred-model",
        data={"preferred_model": "openai:gpt-x", "csrf_token": token.group(1)},
        follow_redirects=False,
    )
    assert saved.status_code == 303  # the form's own token works without the header
    assert (
        bare_client.post(
            "/profile/preferred-model", data={"preferred_model": ""}, follow_redirects=False
        ).status_code
        == 403
    )


@pytest.mark.parametrize("choice", ["ollama:llama3.1", "garbage", "openai:gpt-x "])
def test_an_unknown_preferred_model_is_refused_with_422(client: TestClient, choice: str) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    refused = client.post(
        "/profile/preferred-model", data={"preferred_model": choice}, headers=HTMX
    )

    assert refused.status_code == 422
    assert stored_preferred_model(client) is None


RUNWAY_TODAY = date(2026, 12, 7)


@pytest.fixture
def runway_today(client: TestClient) -> date:
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: RUNWAY_TODAY
    return RUNWAY_TODAY


def stored_runway(client: TestClient) -> date | None:
    with Session(cast(FastAPI, client.app).state.engine) as session:
        return session.exec(select(Developer)).one().runway_end


def test_a_new_profile_has_no_runway_and_the_form_explains_it_with_examples(
    client: TestClient, runway_today: date
) -> None:
    page = create_developer(client).text

    assert 'name="duration"' in page
    for example in ("between jobs", "leaving a job", "launching your own product"):
        assert example in page
    assert "data-runway-end" not in page
    assert stored_runway(client) is None


def test_a_runway_duration_is_stored_as_a_date_and_shown_on_the_profile(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)

    saved = client.post("/profile/runway", data={"duration": "6 months"}, headers=HTMX)

    assert saved.status_code == 200
    assert stored_runway(client) == date(2027, 6, 5)  # 180 days from the fixed today
    for page in (saved.text, client.get("/profile").text):
        assert 'data-runway-end="2027-06-05"' in page
        assert "5 Jun 2027" in page


def test_clearing_the_runway_deletes_it(client: TestClient, runway_today: date) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "6 months"})

    cleared = client.post("/profile/runway/clear", headers=HTMX)

    assert cleared.status_code == 200
    assert stored_runway(client) is None
    assert "data-runway-end" not in client.get("/profile").text


def test_a_plain_form_post_stores_the_runway_and_redirects_to_it(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)

    saved = client.post("/profile/runway", data={"duration": "10 weeks"}, follow_redirects=False)

    assert saved.status_code == 303
    assert saved.headers["location"] == "/profile?open=runway#runway"
    assert stored_runway(client) == date(2027, 2, 15)


@pytest.mark.parametrize("duration", ["", "soon", "0 months", "7 years", "-3 weeks"])
def test_an_unusable_runway_duration_is_refused_and_keeps_the_old_runway(
    client: TestClient, runway_today: date, duration: str
) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "6 months"})

    refused = client.post("/profile/runway", data={"duration": duration}, headers=HTMX)

    assert refused.status_code == 422
    assert "duration such as" in refused.text
    assert stored_runway(client) == date(2027, 6, 5)


def duration_field(page: str) -> str:
    """The runway duration input's tag."""
    found = re.search(r'<input name="duration"[^>]*>', page)
    assert found is not None
    return found[0]


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "no-htmx"])
def test_a_refused_runway_keeps_the_typed_value_in_the_field_next_to_its_error(
    client: TestClient, runway_today: date, headers: dict[str, str]
) -> None:
    create_developer(client)

    refused = client.post("/profile/runway", data={"duration": "soon"}, headers=headers)

    assert refused.status_code == 422
    assert 'value="soon"' in duration_field(refused.text)
    assert 'role="alert"' in refused.text
    assert is_open(settings_card(refused.text, "runway")[0])
    assert stored_runway(client) is None


def test_a_refused_runway_value_is_escaped_in_the_field(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)

    refused = client.post("/profile/runway", data={"duration": '"><b>x'}, headers=HTMX)

    assert refused.status_code == 422
    assert 'value="&#34;&gt;&lt;b&gt;x"' in duration_field(refused.text)
    assert "<b>x" not in refused.text


def test_after_a_saved_runway_the_field_is_empty_again(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)

    saved = client.post("/profile/runway", data={"duration": "6 months"}, headers=HTMX)

    assert saved.status_code == 200
    assert "value=" not in duration_field(saved.text)
    assert stored_runway(client) == date(2027, 6, 5)


def test_no_employment_status_is_asked_or_stored(client: TestClient) -> None:
    page = create_developer(client).text

    assert not re.search(r'name="[^"]*(employ|status|job)[^"]*"', page, re.IGNORECASE)
    columns = {column.name for column in Developer.__table__.columns}  # pyright: ignore[reportAttributeAccessIssue]
    assert not {name for name in columns if re.search("employ|status", name)}


def test_a_runway_value_appears_in_no_log_record(
    client: TestClient, runway_today: date, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    create_developer(client)

    client.post("/profile/runway", data={"duration": "6 months"})
    client.get("/profile")
    client.post("/profile/runway/clear")

    assert "2027-06-05" not in caplog.text
    assert "6 months" not in caplog.text


# --- Runway age (#131): the stored end never moves, so its age is shown and asked about ----


def later_today(client: TestClient, day: date) -> None:
    """Move the app's today forward, as if the developer came back on `day`."""
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: day


def test_the_profile_shows_the_date_the_runway_was_set(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "6 months"})
    later_today(client, date(2026, 12, 20))

    page = client.get("/profile").text

    assert 'data-runway-set-on="2026-12-07"' in page
    assert "set on 7 Dec 2026" in page


def test_a_runway_set_30_days_ago_is_not_asked_about_but_one_set_31_days_ago_is(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "6 months"})

    later_today(client, date(2027, 1, 6))  # 30 days on
    assert "data-runway-stale" not in client.get("/profile").text

    later_today(client, date(2027, 1, 7))  # 31 days on
    page = client.get("/profile").text
    assert "data-runway-stale" in page
    assert "Is your runway still 6 months?" in page
    assert 'action="/profile/runway/confirm"' in page
    assert is_open(settings_card(page, "runway")[0])


def test_a_runway_whose_end_has_passed_says_so_on_the_profile(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "10 weeks"})  # ends 15 Feb 2027

    later_today(client, date(2027, 2, 15))
    assert "data-runway-passed" not in client.get("/profile").text

    later_today(client, date(2027, 2, 16))
    page = client.get("/profile").text
    assert 'data-runway-passed="2027-02-15"' in page
    assert "Your runway ended on" in page
    assert "Is your runway still 10 weeks?" in page


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "no-htmx"])
def test_confirming_an_old_runway_restarts_the_same_duration_from_today(
    client: TestClient, runway_today: date, headers: dict[str, str]
) -> None:
    create_developer(client)
    client.post("/profile/runway", data={"duration": "6 months"})
    later_today(client, date(2027, 2, 1))

    confirmed = client.post("/profile/runway/confirm", headers=headers, follow_redirects=False)

    if headers:
        assert confirmed.status_code == 200
        page = confirmed.text
    else:
        assert confirmed.status_code == 303
        assert confirmed.headers["location"] == "/profile?open=runway#runway"
        page = client.get("/profile").text
    assert stored_runway(client) == date(2027, 7, 31)  # 180 days from 1 Feb 2027
    assert 'data-runway-set-on="2027-02-01"' in page
    assert "data-runway-stale" not in page


def test_confirming_without_a_runway_changes_nothing(
    client: TestClient, runway_today: date
) -> None:
    create_developer(client)

    confirmed = client.post("/profile/runway/confirm", follow_redirects=False)

    assert confirmed.status_code == 303
    assert stored_runway(client) is None


# --- Domain experience: domains the developer has worked in, with whole years -------------


def add_domain(client: TestClient, domain: str = "healthtech", years: str = "3", **kwargs):
    return client.post("/profile/domains", data={"domain": domain, "years": years}, **kwargs)


def domain_rows(page: str) -> dict[str, str]:
    """The domain experience rows of the profile page: domain -> years."""
    return {
        m["domain"]: m["years"]
        for m in re.finditer(
            r'data-domain-experience="(?P<domain>[^"]*)" data-years="(?P<years>\d+)"', page
        )
    }


def domain_experience_id(page: str, domain: str) -> int:
    row = page.split(f'data-domain-experience="{domain}"')[0].rsplit("<tr", 1)[1]
    return int(row.split('id="domain-experience-', 1)[1].split('"', 1)[0])


def test_adding_domain_experience_lists_it_with_its_years_on_the_profile(
    client: TestClient,
) -> None:
    create_developer(client)

    response = add_domain(client, "healthtech", "3", headers=HTMX)

    assert response.status_code == 200
    assert "<html" not in response.text  # an HTMX partial
    assert domain_rows(response.text) == {"healthtech": "3"}
    assert domain_rows(client.get("/profile").text) == {"healthtech": "3"}


@pytest.mark.parametrize("years", ["-1", "51", "1.5", "three", "", "1e1", "+3"])
def test_domain_years_are_validated_like_skill_years_and_nothing_is_stored(
    client: TestClient, years: str
) -> None:
    create_developer(client)

    response = add_domain(client, "fintech", years, headers=HTMX)

    assert response.status_code == 422
    assert YEARS_ERROR in response.text
    assert domain_rows(client.get("/profile").text) == {}


@pytest.mark.parametrize("years", ["0", "50"])
def test_domain_years_from_0_to_50_are_stored(client: TestClient, years: str) -> None:
    create_developer(client)

    assert add_domain(client, "fintech", years, headers=HTMX).status_code == 200

    assert domain_rows(client.get("/profile").text) == {"fintech": years}


@pytest.mark.parametrize("domain", ["", "   ", "x" * 41])
def test_a_blank_or_too_long_domain_is_refused_and_nothing_is_stored(
    client: TestClient, domain: str
) -> None:
    create_developer(client)

    response = add_domain(client, domain, "2", headers=HTMX)

    assert response.status_code == 422
    assert "Enter a domain of 1 to 40 characters." in response.text
    assert domain_rows(client.get("/profile").text) == {}


def test_a_free_text_domain_is_trimmed_and_its_spaces_collapsed(client: TestClient) -> None:
    create_developer(client)

    add_domain(client, "  Space   Tech ", "2", headers=HTMX)

    assert domain_rows(client.get("/profile").text) == {"Space Tech": "2"}


@pytest.mark.parametrize("spelling", ["FinTech", " FINTECH ", "fintech"])
def test_a_free_text_domain_matching_the_list_ignoring_case_is_the_list_entry(
    client: TestClient, spelling: str
) -> None:
    create_developer(client)
    add_domain(client, "fintech", "2", headers=HTMX)

    add_domain(client, spelling, "5", headers=HTMX)

    assert domain_rows(client.get("/profile").text) == {"fintech": "5"}


def test_free_text_domains_are_deduplicated_ignoring_case(client: TestClient) -> None:
    create_developer(client)
    add_domain(client, "Space Tech", "2", headers=HTMX)

    add_domain(client, "space  tech", "4", headers=HTMX)

    assert domain_rows(client.get("/profile").text) == {"Space Tech": "4"}


def test_editing_domain_experience_changes_its_years_in_place(client: TestClient) -> None:
    create_developer(client)
    page = add_domain(client, "healthtech", "3", headers=HTMX).text
    row_id = domain_experience_id(page, "healthtech")

    response = client.post(f"/profile/domains/{row_id}", data={"years": "5"}, headers=HTMX)

    assert response.status_code == 200
    assert domain_rows(response.text) == {"healthtech": "5"}
    assert domain_rows(client.get("/profile").text) == {"healthtech": "5"}


def test_editing_domain_experience_with_invalid_years_is_refused(client: TestClient) -> None:
    create_developer(client)
    row_id = domain_experience_id(
        add_domain(client, "healthtech", "3", headers=HTMX).text, "healthtech"
    )

    response = client.post(f"/profile/domains/{row_id}", data={"years": "51"}, headers=HTMX)

    assert response.status_code == 422
    assert YEARS_ERROR in response.text
    assert domain_rows(client.get("/profile").text) == {"healthtech": "3"}


def test_removing_domain_experience_drops_it_from_the_profile(client: TestClient) -> None:
    create_developer(client)
    add_domain(client, "fintech", "1", headers=HTMX)
    page = add_domain(client, "healthtech", "3", headers=HTMX).text

    response = client.post(
        f"/profile/domains/{domain_experience_id(page, 'healthtech')}/delete", headers=HTMX
    )

    assert response.status_code == 200
    assert domain_rows(response.text) == {"fintech": "1"}
    assert domain_rows(client.get("/profile").text) == {"fintech": "1"}


def test_domain_experience_of_another_developer_is_not_found(client: TestClient) -> None:
    create_developer(client)
    row_id = domain_experience_id(add_domain(client, "fintech", "2", headers=HTMX).text, "fintech")
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")

    edit = client.post(f"/profile/domains/{row_id}", data={"years": "9"}, headers=HTMX)
    remove = client.post(f"/profile/domains/{row_id}/delete", headers=HTMX)

    assert edit.status_code == remove.status_code == 404


def test_domain_experience_works_with_plain_form_posts_and_no_javascript(
    client: TestClient,
) -> None:
    create_developer(client)

    added = add_domain(client, "healthtech", "3", follow_redirects=False)
    row_id = domain_experience_id(client.get("/profile").text, "healthtech")
    edited = client.post(f"/profile/domains/{row_id}", data={"years": "4"}, follow_redirects=False)
    refused = add_domain(client, "fintech", "99")
    removed = client.post(f"/profile/domains/{row_id}/delete", follow_redirects=False)

    assert (added.status_code, edited.status_code, removed.status_code) == (303, 303, 303)
    assert added.headers["location"].startswith("/profile")
    assert refused.status_code == 422
    assert "<html" in refused.text  # the whole page, with the error
    assert YEARS_ERROR in refused.text
    assert domain_rows(client.get("/profile").text) == {}


def test_two_identical_domain_submits_at_once_store_one_row_with_the_last_years(
    client: TestClient,
) -> None:
    create_developer(client)
    engine = cast(Engine, cast(FastAPI, client.app).state.engine)
    raced: list[bool] = []

    def other_request(conn: Connection, *args: object) -> None:
        """Just before this request inserts the domain it found missing, another request
        stores it."""
        statement = str(args[1])
        if raced or not statement.startswith("INSERT INTO domain_experience"):
            return
        raced.append(True)
        with another_connection(engine).begin() as other:
            other.execute(
                text(
                    "INSERT INTO domain_experience (developer_id, domain, domain_key, years)"
                    " VALUES (1, 'fintech', 'fintech', 1)"
                )
            )

    event.listen(engine, "before_cursor_execute", other_request)
    try:
        response = add_domain(client, "fintech", "5", headers=HTMX)
    finally:
        event.remove(engine, "before_cursor_execute", other_request)

    assert raced
    assert response.status_code == 200
    assert domain_rows(client.get("/profile").text) == {"fintech": "5"}


# --- Onboarding (#191): skills first while the profile is empty --------------------------


def headings(page: str) -> list[str]:
    """The text of the page's h2 headings, in order."""
    return [
        re.sub(r"<[^>]+>|\s+", " ", h).strip()
        for h in re.findall(r"<h2[^>]*>(.*?)</h2>", page, re.S)
    ]


def test_an_empty_profile_asks_for_skills_first_then_the_goal(client: TestClient) -> None:
    page = create_developer(client).text

    steps = [h for h in headings(page) if "·" in h]
    assert steps == ["1 · Your skills", "2 · Your goal"]
    skills_step = page[page.index("1 · Your skills") : page.index("2 · Your goal")]
    for form in ("/profile/github-import", "/profile/skills", "/profile/custom-skills"):
        assert f'hx-post="{form}"' in skills_step
    assert "Add a few skills first, so your path skips what you already know." in page


def test_with_one_skill_the_goal_comes_first_and_no_steps_are_numbered(
    client: TestClient,
) -> None:
    create_developer(client)
    add_graph_skill(client, NEXT_JS)

    page = client.get("/profile").text

    titles = headings(page)
    assert not [h for h in titles if "·" in h]
    assert titles.index("Choose a goal") < titles.index("Skill profile")
    assert "Add a few skills first" not in page


# --- Settings fold away (#191) -----------------------------------------------------------

SETTINGS = {"domains": "domain-experience", "runway": "runway", "model": "preferred-model"}


def settings_card(page: str, card: str) -> tuple[str, str]:
    """The opening tag and the summary text of a settings card."""
    found = re.search(
        rf'(<details id="{SETTINGS[card]}"[^>]*>)\s*<summary[^>]*>(.*?)</summary>', page, re.S
    )
    assert found is not None, card
    return found[1], " ".join(re.sub(r"<[^>]+>", "", found[2]).split())


def is_open(tag: str) -> bool:
    return re.search(r"\sopen(?=[\s>])", tag) is not None


def test_the_settings_render_closed_at_the_bottom_with_a_summary_of_each_value(
    client: TestClient, runway_today: date
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    page = client.get("/profile").text

    assert headings(page)[-1] == "Settings"
    assert page.index("1 · Your skills") < page.index(">Settings<")
    summaries = {card: settings_card(page, card) for card in SETTINGS}
    assert not any(is_open(tag) for tag, _ in summaries.values())
    assert {card: summary for card, (_, summary) in summaries.items()} == {
        "domains": "Domain experience · none yet",
        "runway": "Runway · not set",
        "model": "Preferred model · Default order",
    }


def test_a_settings_card_opens_after_a_save_with_its_new_summary(
    client: TestClient, runway_today: date
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    saved = {
        "domains": add_domain(client, "fintech", "3", headers=HTMX).text,
        "runway": client.post("/profile/runway", data={"duration": "10 weeks"}, headers=HTMX).text,
        "model": client.post(
            "/profile/preferred-model", data={"preferred_model": "openai:gpt-x"}, headers=HTMX
        ).text,
    }

    expected = {
        "domains": "Domain experience · fintech (3 years)",
        "runway": "Runway · ends 15 Feb 2027",
        "model": "Preferred model · OpenAI · gpt-x",
    }
    for card, page in saved.items():
        tag, summary = settings_card(page, card)
        assert is_open(tag) and summary == expected[card], card
    page = client.get("/profile").text
    for card in SETTINGS:
        tag, summary = settings_card(page, card)
        assert not is_open(tag) and summary == expected[card], card


@pytest.mark.parametrize(
    ("card", "url", "data"),
    [
        ("domains", "/profile/domains", {"domain": "fintech", "years": "3"}),
        ("runway", "/profile/runway", {"duration": "10 weeks"}),
        ("model", "/profile/preferred-model", {"preferred_model": "openai:gpt-x"}),
    ],
)
def test_without_js_a_save_comes_back_to_its_settings_card_open(
    client: TestClient, card: str, url: str, data: dict[str, str]
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    saved = client.post(url, data=data, follow_redirects=False)
    page = client.get(saved.headers["location"]).text

    assert saved.status_code == 303
    assert saved.headers["location"].startswith(f"/profile?open={card}#")
    for other in SETTINGS:
        assert is_open(settings_card(page, other)[0]) is (other == card), other


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "no-htmx"])
@pytest.mark.parametrize(
    ("card", "url", "data"),
    [
        ("domains", "/profile/domains", {"domain": "fintech", "years": "-1"}),
        ("runway", "/profile/runway", {"duration": "soon"}),
        ("model", "/profile/preferred-model", {"preferred_model": "garbage"}),
    ],
)
def test_a_refused_setting_shows_its_card_open_with_the_error(
    client: TestClient, headers: dict[str, str], card: str, url: str, data: dict[str, str]
) -> None:
    use_chat_models(client, FakeChatModel(), choices=(OPENAI,))
    create_developer(client)

    refused = client.post(url, data=data, headers=headers)

    assert refused.status_code == 422
    assert 'role="alert"' in refused.text
    assert is_open(settings_card(refused.text, card)[0])
