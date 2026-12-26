"""FastAPI serves the React website's build at /app (#298). The build here is invented: these
tests need no Node. The real one is tested in a browser (`frontend/e2e/`)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import LOCAL_URL
from tests.hosted import FakeSignInService, hosted_app, hosted_browser

PAGE = "<title>The website</title>"
SCRIPT = "assets/index-abc123.js"
BROWSER = {"Accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def build(tmp_path: Path) -> Path:
    folder = tmp_path / "dist"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text(PAGE)
    (folder / SCRIPT).write_text("// script")
    return folder


@pytest.fixture
def site(settings: Settings, build: Path) -> Iterator[TestClient]:
    with TestClient(create_app(settings, website_build=build), base_url=LOCAL_URL) as client:
        yield client


@pytest.mark.parametrize("path", ["/app", "/app/", "/app/roadmaps/3", "/app/no/such/page"])
def test_every_address_of_the_website_opens_it_and_is_checked_again(
    site: TestClient, path: str
) -> None:
    page = site.get(path, headers=BROWSER)

    assert (page.status_code, page.text) == (200, PAGE)
    assert page.headers["Cache-Control"] == "no-cache"


def test_files_named_by_their_content_are_kept_by_the_browser(site: TestClient) -> None:
    script = site.get(f"/app/{SCRIPT}")

    assert script.text == "// script"
    assert "immutable" in script.headers["Cache-Control"]


@pytest.mark.parametrize("headers", [{}, BROWSER])
@pytest.mark.parametrize("name", ["index-old.js", "", "no/such/page"])
def test_a_missing_file_is_not_the_website(
    site: TestClient, name: str, headers: dict[str, str]
) -> None:
    missing = site.get(f"/app/assets/{name}", headers=headers)

    assert missing.status_code == 404
    assert "immutable" not in missing.headers.get("Cache-Control", "")


@pytest.mark.parametrize("path", ["/api/v1/no-such-thing", "/api/v1", "/api/v2/x", "/api"])
def test_an_unknown_api_address_is_a_json_error_not_the_website(
    site: TestClient, path: str
) -> None:
    answer = site.get(path, headers=BROWSER)

    assert answer.status_code == 404
    assert "json" in answer.headers["content-type"]
    assert answer.json()


def test_the_pages_stay_where_they_are(site: TestClient) -> None:
    assert "Choose your profile" in site.get("/", headers=BROWSER).text


def test_without_a_build_the_app_starts_and_says_how_to_make_one(
    settings: Settings, tmp_path: Path
) -> None:
    build = tmp_path / "dist"
    with TestClient(create_app(settings, website_build=build), base_url=LOCAL_URL) as client:
        missing = client.get("/app/profile", headers=BROWSER)
        assert client.get("/").status_code == 200
        build.mkdir()
        (build / "index.html").write_text(PAGE)
        built = client.get("/app/profile", headers=BROWSER)

    assert missing.status_code == 503
    assert "make website" in missing.json()["detail"]
    assert built.text == PAGE


def test_the_hosted_site_lets_browsers_keep_only_the_hashed_files(
    database_url: str, build: Path
) -> None:
    with hosted_browser(hosted_app(database_url, FakeSignInService(), build)) as site:
        page, script = site.get("/app/", headers=BROWSER), site.get(f"/app/{SCRIPT}")

    assert page.headers["Cache-Control"] == "no-store"
    assert "immutable" in script.headers["Cache-Control"]
