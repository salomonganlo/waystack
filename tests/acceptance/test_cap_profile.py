"""Capability 1 — skill profile, through the HTTP seam (TestClient + temporary SQLite)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine, delete

from app.config import Settings
from app.main import create_app
from app.models import Developer
from tests.conftest import FAKE_SESSION_KEY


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
NEXT_JS = 113


def profile_row(page: str, marker: str) -> str:
    """The opening tag of the skill profile row carrying `marker`."""
    rows = [tag for tag in page.split("<tr ")[1:] if marker in tag.split(">", 1)[0]]
    assert len(rows) == 1, f"expected one row with {marker}, found {len(rows)}"
    return rows[0].split(">", 1)[0]


def add_graph_skill(
    client: TestClient, skill_id: int | str, level: str = "Intermediate", years: str = "1.5"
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


def test_adding_a_graph_skill_stores_level_years_and_manual_source(client: TestClient) -> None:
    create_developer(client)

    response = add_graph_skill(client, NEXT_JS, "Intermediate", "1.5")

    assert response.status_code == 200
    assert "<html" not in response.text  # an HTMX partial, not a full page
    assert "JavaScript › Node.js › Next.js" in response.text
    page = client.get("/profile").text
    row = profile_row(page, f'data-skill-id="{NEXT_JS}"')
    for shown in ('data-level="Intermediate"', 'data-years="1.5"', 'data-source="manual"'):
        assert shown in row


def test_adding_the_same_graph_skill_twice_updates_it(client: TestClient) -> None:
    create_developer(client)
    add_graph_skill(client, NEXT_JS, "Beginner", "0.5")

    add_graph_skill(client, NEXT_JS, "Advanced", "3")

    page = client.get("/profile").text
    assert page.count(f'data-skill-id="{NEXT_JS}"') == 1
    row = profile_row(page, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Advanced"' in row
    assert 'data-years="3.0"' in row


def test_adding_an_unknown_graph_skill_is_refused(client: TestClient) -> None:
    create_developer(client)

    response = add_graph_skill(client, 999_999)

    assert response.status_code == 422
    assert "not in the skill graph" in response.text


def add_custom_skill(client: TestClient, name: str, level: str = "Beginner", years: str = "0.5"):
    return client.post(
        "/profile/custom-skills",
        data={"name": name, "level": level, "years": years},
        headers=HTMX,
    )


def test_adding_a_custom_skill_stores_it_with_level_and_years(client: TestClient) -> None:
    create_developer(client)

    response = add_custom_skill(client, "Rust", "Beginner", "0.5")

    assert response.status_code == 200
    assert "Rust" in response.text
    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    for shown in ('data-level="Beginner"', 'data-years="0.5"', 'data-source="manual"'):
        assert shown in row


def test_adding_the_same_custom_skill_twice_updates_it(client: TestClient) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust", "Beginner", "0.5")

    add_custom_skill(client, " rust ", "Intermediate", "2")

    row = profile_row(client.get("/profile").text, 'data-custom="true"')
    assert 'data-level="Intermediate"' in row


@pytest.mark.parametrize("name", ["Next.js", "next.js", "  PYTHON "])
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
        ("Expert", "-1", "from 0 to 50"),
        ("Expert", "50.5", "from 0 to 50"),
        ("Expert", "many", "from 0 to 50"),
        ("Expert", "", "from 0 to 50"),
    ],
    ids=["unknown-level", "no-level", "negative-years", "too-many-years", "text-years", "no-years"],
)
def test_an_invalid_level_or_years_is_refused_with_a_message(
    client: TestClient, level: str, years: str, message: str
) -> None:
    create_developer(client)

    graph_response = add_graph_skill(client, NEXT_JS, level, years)
    custom_response = add_custom_skill(client, "Rust", level, years)

    for response in (graph_response, custom_response):
        assert response.status_code == 422
        assert message in response.text
    assert "No skills yet" in client.get("/profile").text


@pytest.mark.parametrize("years", ["0", "1.5", "50"])
def test_years_from_0_to_50_with_decimals_are_accepted(client: TestClient, years: str) -> None:
    create_developer(client)

    assert add_graph_skill(client, NEXT_JS, "Expert", years).status_code == 200


def profile_skill_id(page: str, marker: str) -> int:
    """The id of the profile row carrying `marker`, as the edit and remove controls use it."""
    row = profile_row(page, marker)
    return int(row.split('id="profile-skill-', 1)[1].split('"', 1)[0])


def test_editing_a_skill_updates_it_in_place_and_persists(client: TestClient) -> None:
    create_developer(client)
    page = add_graph_skill(client, NEXT_JS, "Beginner", "1").text
    row_id = profile_skill_id(page, f'data-skill-id="{NEXT_JS}"')

    response = client.put(
        f"/profile/skills/{row_id}", data={"level": "Expert", "years": "4.5"}, headers=HTMX
    )

    assert response.status_code == 200
    assert "<html" not in response.text
    row = profile_row(client.get("/profile").text, f'data-skill-id="{NEXT_JS}"')
    assert 'data-level="Expert"' in row
    assert 'data-years="4.5"' in row


def test_editing_a_custom_skill_with_invalid_years_is_refused(client: TestClient) -> None:
    create_developer(client)
    page = add_custom_skill(client, "Elixir", "Beginner", "1").text
    row_id = profile_skill_id(page, 'data-custom="true"')

    response = client.put(
        f"/profile/skills/{row_id}", data={"level": "Expert", "years": "51"}, headers=HTMX
    )

    assert response.status_code == 422
    assert "from 0 to 50" in response.text
    assert 'data-years="1.0"' in profile_row(client.get("/profile").text, 'data-custom="true"')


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

    forged = TestClient(create_app(settings.model_copy(update={"session_secret": None})))
    with forged:
        forged.cookies.set("session", cookie)
        response = forged.get("/", follow_redirects=False)

    assert response.status_code == 200  # a cookie signed with another key is ignored
    assert "New profile" in response.text


def test_no_secret_value_is_stored_in_the_database(client: TestClient, settings: Settings) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust")

    database_file = Path(settings.database_url.removeprefix("sqlite:///"))
    assert FAKE_SESSION_KEY.encode() not in database_file.read_bytes()
