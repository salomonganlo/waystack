"""What the hosted site tells browsers to refuse (#306), and that the website needs none of it."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import CsrfTestClient
from tests.hosted import ISSUER, SITE, FakeSignInService, hosted_app, hosted_browser, sign_in

FRONTEND = Path(__file__).parents[2] / "frontend"
BROWSER = {"Accept": "text/html"}


@pytest.fixture
def service() -> FakeSignInService:
    return FakeSignInService()


@pytest.fixture
def site(database_url: str, service: FakeSignInService, tmp_path: Path) -> Iterator[CsrfTestClient]:
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.js").write_text("// script")
    (tmp_path / "index.html").write_text("<!doctype html>")
    with hosted_browser(hosted_app(database_url, service, tmp_path)) as browser:
        yield browser


def policy_of(value: str) -> dict[str, set[str]]:
    directives = (part.split() for part in value.split(";"))
    return {name: set(sources) for name, *sources in directives}


def test_every_kind_of_answer_has_the_headers(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    answers = [
        site.get("/"),  # signed out
        sign_in(site, service),
        site.get("/profile"),
        site.get("/api/v1/profile"),
        site.get("/api/v1/nothing"),
        site.get("/assets/a.js"),
        site.get("/no/such/page", headers=BROWSER),
        site.put("/api/v1/profile/runway", headers={"X-CSRF-Token": "wrong"}),
        site.get("/", headers={"Host": "other.example.com"}),
    ]

    assert [a.status_code for a in answers] == [200, 303, 200, 200, 404, 200, 404, 403, 400]
    for answer in answers:
        headers = answer.headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert headers["Strict-Transport-Security"] == "max-age=63072000"
        assert headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert "camera=()" in headers["Permissions-Policy"]
        assert len(headers.get_list("Content-Security-Policy")) == 1


def test_the_policy_allows_the_sites_own_files_and_nothing_inline(site: CsrfTestClient) -> None:
    policy = policy_of(site.get("/").headers["Content-Security-Policy"])

    assert policy["default-src"] == {"'self'"}  # scripts, styles, fonts and requests
    assert not policy.keys() & {"script-src", "script-src-elem", "style-src", "connect-src"}
    assert not policy.keys() & {"script-src-attr", "style-src-attr", "style-src-elem"}
    assert policy["frame-ancestors"] == policy["object-src"] == policy["base-uri"] == {"'none'"}


def test_the_policy_lets_a_sign_out_reach_the_sign_in_service_and_come_back(
    site: CsrfTestClient, service: FakeSignInService
) -> None:
    """Chrome holds a redirect after a form to `form-action` too."""
    policy = policy_of(site.get("/").headers["Content-Security-Policy"])
    sign_in(site, service)

    address = site.post("/auth/logout", follow_redirects=False).headers["Location"]

    origin = ISSUER.removesuffix("/oidc")
    assert address.startswith(f"{origin}/")
    assert policy["form-action"] == {"'self'", SITE, origin}


def test_local_mode_sends_none(client: TestClient) -> None:
    headers = client.get("/").headers

    assert "Content-Security-Policy" not in headers
    assert "Strict-Transport-Security" not in headers


def test_the_websites_file_needs_nothing_that_the_policy_refuses() -> None:
    """What React draws, the browser tests open under the hosted site's policy."""
    markup = (FRONTEND / "index.html").read_text()

    for script in re.findall(r"<script\b[^>]*>", markup):
        assert re.search(r'src="/[^/]', script)
    assert not re.search(r"<style|\s(style|on[a-z]+)=|javascript:", markup)
    assert not re.search(r'<(iframe|object|embed|base)\b|(src|href)="http', markup)
