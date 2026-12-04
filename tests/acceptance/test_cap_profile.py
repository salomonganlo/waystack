"""Capability 1 — skill profile, through the HTTP seam (TestClient + temporary SQLite)."""

import pytest
from fastapi.testclient import TestClient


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
