"""How often one developer of the hosted site may import from GitHub (#306)."""

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.github_import import TooManyImports, scan_github
from app.models import Account, Developer
from app.roadmaps import Roadmaps
from app.web import get_github_client, get_now
from tests.acceptance.test_cap_profile import create_developer, import_github
from tests.conftest import CsrfTestClient, FakeGitHub
from tests.hosted import ADA, FakeSignInService, hosted_app, hosted_browser, sign_in

PER_HOUR = 5
API = "/api/v1/profile/github-import"
BO = {**ADA, "sub": "bo", "name": "Bo Example", "email": "bo@example.com"}
START = datetime(2030, 1, 7, 9, tzinfo=UTC)


class Hosted:
    """The hosted site with a fake GitHub, at a time the test sets."""

    def __init__(self, first: CsrfTestClient, service: FakeSignInService) -> None:
        self.first, self.service, self.github = first, service, FakeGitHub()
        self.app = cast(FastAPI, first.app)
        self.app.dependency_overrides[get_github_client] = lambda: self.github
        self.at(timedelta())

    def at(self, later: timedelta) -> None:
        self.app.dependency_overrides[get_now] = lambda: START + later

    def browser(self, person: dict[str, Any]) -> CsrfTestClient:
        browser = hosted_browser(self.app)
        browser.portal = self.first.portal
        assert sign_in(browser, self.service, person).status_code == 303
        return browser


@pytest.fixture
def site(database_url: str) -> Iterator[Hosted]:
    service = FakeSignInService()
    with hosted_browser(hosted_app(database_url, service)) as first:
        yield Hosted(first, service)


def api_import(client: TestClient) -> httpx2.Response:
    return client.post(API, json={"username": "dev-example"})


def test_a_sixth_import_in_an_hour_is_refused_on_the_page_and_in_the_api(site: Hosted) -> None:
    ada = site.browser(dict(ADA))
    for _ in range(PER_HOUR - 1):
        assert import_github(ada).status_code == 200
    site.at(timedelta(minutes=19, seconds=30))
    assert api_import(ada).status_code == 200
    asked = len(site.github.usernames)

    page, answer = import_github(ada), api_import(ada)

    words = (
        "You can import from GitHub 5 times an hour. Try again in 41 minutes,"
        " or add your skills by hand."
    )
    assert page.status_code == 429
    assert words in page.text
    assert (answer.status_code, answer.headers["Retry-After"]) == (429, "2430")
    problem = answer.json()
    assert problem["type"] == "urn:waystack:problem:too-many-imports"
    assert problem["detail"] == words
    assert len(site.github.usernames) == asked  # GitHub is not asked


def test_the_limit_is_the_developers_in_all_their_browsers_and_no_one_elses(site: Hosted) -> None:
    for _ in range(PER_HOUR):
        assert import_github(site.browser(dict(ADA))).status_code == 200

    assert import_github(site.browser(dict(ADA))).status_code == 429
    assert import_github(site.browser(BO)).status_code == 200


def test_an_hour_after_the_first_import_there_are_five_again(site: Hosted) -> None:
    ada = site.browser(dict(ADA))
    for _ in range(PER_HOUR):
        import_github(ada)
    site.at(timedelta(minutes=59, seconds=59))
    assert "Try again in 1 minute," in import_github(ada).text

    site.at(timedelta(hours=1))

    assert [import_github(ada).status_code for _ in range(PER_HOUR + 1)] == [200] * PER_HOUR + [429]


def test_a_username_that_cannot_exist_does_not_count(site: Hosted) -> None:
    ada = site.browser(dict(ADA))
    for _ in range(PER_HOUR + 1):
        assert import_github(ada, "not a name").status_code == 422

    assert import_github(ada).status_code == 200


def test_local_mode_has_no_limit(client: TestClient) -> None:
    create_developer(client)

    assert {import_github(client).status_code for _ in range(PER_HOUR + 3)} == {200}


def test_imports_at_the_same_time_cannot_pass_the_limit_together(site: Hosted) -> None:
    site.browser(dict(ADA))
    state = site.app.state

    def one_import(_: int) -> bool:
        with Session(state.engine) as session:
            developer = session.exec(select(Developer)).one()
            roadmaps = Roadmaps(session, state.skill_graph, developer)
            scan = scan_github(roadmaps, site.github, "dev-example", per_hour=PER_HOUR, now=START)
            try:
                asyncio.run(scan)
            except TooManyImports:
                return False
            return True

    with ThreadPoolExecutor(12) as pool:
        allowed = list(pool.map(one_import, range(12)))

    assert sum(allowed) == PER_HOUR
    with Session(state.engine) as session:
        assert session.exec(select(Account.github_imports)).one() == PER_HOUR
