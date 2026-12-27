"""FastAPI serves the React website's build at / (#298, #304). The build here is invented: these
tests need no Node. The real one is tested in a browser (`frontend/e2e/`)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.accounts import Problem
from app.config import PROJECT_ROOT, Settings
from app.main import create_app
from app.website import PAGES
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


PROBLEM_PAGE = "/sign-in-problem/{name}"  # the hosted site's
OPENED = [
    re.sub(r"\{[^}]+\}", "3", address.replace("{outcome}", "being-deleted"))
    for address in PAGES
    if address != PROBLEM_PAGE
]


def test_the_app_knows_every_page_of_the_website() -> None:
    routes = "".join(
        file.read_text() for file in (PROJECT_ROOT / "frontend" / "src").rglob("routes.tsx")
    )
    paths = set(re.findall(r'path: "([^"*]+)"', routes))  # `*` is "Page not found"

    known = {re.sub(r"\{[^}]+\}", ":", address).strip("/") for address in PAGES}
    assert {re.sub(r":\w+", ":", path) for path in paths} | {""} == known


@pytest.mark.parametrize("path", [*OPENED, "/profile?open=runway", "/roadmaps/999"])
@pytest.mark.parametrize("headers", [{}, BROWSER])
def test_every_address_of_a_page_opens_it_and_is_checked_again(
    site: TestClient, path: str, headers: dict[str, str]
) -> None:
    page = site.get(path, headers=headers, follow_redirects=False)

    assert (page.status_code, page.text) == (200, PAGE)
    assert page.headers["Cache-Control"] == "no-cache"
    assert "set-cookie" not in page.headers
    assert site.head(path).status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/no/such/page",
        "/roadmaps",
        "/roadmaps/abc",
        "/roadmaps/3/versions/x",
        "/roadmaps/-1",
        "/account-deleted/x",
        "/account-deleted/being deleted",
        "/sign-in-problem/expired",  # nobody signs in to local mode
        "/static/css/app.css",
        "/developers",
        "/auth/login",  # only the hosted site has it
    ],
)
def test_an_unknown_address_shows_the_websites_own_page_with_the_status_404(
    site: TestClient, path: str
) -> None:
    page = site.get(path, headers=BROWSER)
    script = site.get(path)

    assert (page.status_code, page.text) == (404, PAGE)
    assert page.headers["Cache-Control"] == "no-cache"
    assert (script.status_code, script.json()) == (404, {"detail": "Not Found"})


def test_the_hosted_site_has_a_page_for_each_sign_in_problem_and_no_other(
    database_url: str, build: Path
) -> None:
    app = hosted_app(database_url, FakeSignInService(), website_build=build)
    with hosted_browser(app) as site:
        pages = [site.get(f"/sign-in-problem/{problem}", headers=BROWSER) for problem in Problem]
        unknown = site.get("/sign-in-problem/zzz", headers=BROWSER)

    assert {(page.status_code, page.text) for page in pages} == {(200, PAGE)}
    assert (unknown.status_code, unknown.text) == (404, PAGE)


def test_an_address_of_thousands_of_digits_is_no_server_error(site: TestClient) -> None:
    assert site.get(f"/roadmaps/{'9' * 5000}", headers=BROWSER).status_code == 200


def test_a_slash_at_the_end_leads_to_the_page(site: TestClient) -> None:
    assert site.get("/profile/", headers=BROWSER).url.path == "/profile"


@pytest.mark.parametrize(
    ("former", "now"),
    [
        ("/app", "/"),
        ("/app/", "/"),
        ("/app/roadmaps/3", "/roadmaps/3"),
        ("/app/profile?open=runway", "/profile?open=runway"),
        ("/app/no/such%3Fpage", "/no/such%3Fpage"),
        ("/app//evil.example.com", "/evil.example.com"),
        ("/app/%5Cevil.example.com", "/evil.example.com"),
        ("/app/%09/evil.example.com", "/%09/evil.example.com"),
        ("/app/https://evil.example.com", "/https%3A//evil.example.com"),
    ],
)
def test_an_address_from_when_the_website_was_at_app_leads_to_the_page_now(
    site: TestClient, former: str, now: str
) -> None:
    """A browser keeps the part after `#` by itself."""
    moved = site.get(former, follow_redirects=False)

    assert (moved.status_code, moved.headers["Location"]) == (307, now)


def test_files_named_by_their_content_are_kept_by_the_browser(site: TestClient) -> None:
    script = site.get(f"/{SCRIPT}")

    assert script.text == "// script"
    assert "immutable" in script.headers["Cache-Control"]


@pytest.mark.parametrize("headers", [{}, BROWSER])
@pytest.mark.parametrize("name", ["index-old.js", "", "no/such/page", "../index.html"])
def test_a_missing_file_is_not_the_website(
    site: TestClient, name: str, headers: dict[str, str]
) -> None:
    missing = site.get(f"/assets/{name}".replace("..", "%2e%2e"), headers=headers)

    assert missing.status_code == 404
    assert PAGE not in missing.text
    assert "immutable" not in missing.headers.get("Cache-Control", "")


@pytest.mark.parametrize("path", ["/api/v1/no-such-thing", "/api/v1", "/api/v2/x", "/api"])
def test_an_unknown_api_address_is_a_json_error_not_the_website(
    site: TestClient, path: str
) -> None:
    answer = site.get(path, headers=BROWSER)

    assert answer.status_code == 404
    assert "json" in answer.headers["content-type"]
    assert answer.json()


@pytest.mark.parametrize("path", ["/profile", "/no/such/page"])
def test_nothing_can_be_sent_to_a_page(site: TestClient, path: str) -> None:
    answer = site.post(path, headers=BROWSER)

    assert answer.status_code == (405 if path == "/profile" else 404)
    assert PAGE not in answer.text


def test_the_apps_own_addresses_are_not_the_websites(site: TestClient) -> None:
    assert "swagger" in site.get("/docs", headers=BROWSER).text
    assert site.get("/openapi.json", headers=BROWSER).json()["info"]["title"] == "Waystack"
    signed_out = site.get("/account/export", headers=BROWSER, follow_redirects=False)
    assert (signed_out.status_code, signed_out.headers["Location"]) == (303, "/")


def test_without_a_build_the_app_starts_and_says_how_to_make_one(
    settings: Settings, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    build = tmp_path / "dist"
    with TestClient(create_app(settings, website_build=build), base_url=LOCAL_URL) as client:
        assert "make website" in caplog.text
        for path in ("/", "/profile", "/no/such/page"):
            missing = client.get(path, headers=BROWSER)
            assert missing.status_code == 503
            assert missing.headers["Content-Type"].startswith("text/plain")
            assert "Run `make website`" in missing.text
        for headers in ({}, BROWSER):
            assert client.get(f"/{SCRIPT}", headers=headers).status_code == 404
        assert client.get("/api/v1/session").status_code == 200
        (build / "assets").mkdir(parents=True)
        (build / "index.html").write_text(PAGE)
        (build / SCRIPT).write_text("// script")
        assert client.get("/profile", headers=BROWSER).text == PAGE
        assert client.get(f"/{SCRIPT}").text == "// script"


def test_the_hosted_site_lets_browsers_keep_only_the_hashed_files(
    database_url: str, build: Path
) -> None:
    with hosted_browser(hosted_app(database_url, FakeSignInService(), build)) as site:
        page, script = site.get("/", headers=BROWSER), site.get(f"/{SCRIPT}")
        unknown = site.get("/no/such/page", headers=BROWSER)
        api_description = site.get("/openapi.json", headers=BROWSER)

    assert (page.status_code, page.headers["Cache-Control"]) == (200, "no-store")
    assert (unknown.status_code, unknown.headers["Cache-Control"]) == (404, "no-store")
    assert "immutable" in script.headers["Cache-Control"]
    assert api_description.status_code == 404
