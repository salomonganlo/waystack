"""The AI budget on the hosted site (ADR 0005, #260): it is there without any setting, its calls
are the signed-in developer's, and its messages name nobody."""

import logging
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlmodel import Session, select

from app.domain.budget import DECIDED, TOO_MANY_REQUESTS, UNCHECKED
from app.models import Account, LedgerEntry
from tests.acceptance.test_api_free_text_goals import CLINIC, QUESTIONS, QUESTIONS_URL
from tests.acceptance.test_cap_agent import ANTHROPIC
from tests.conftest import CsrfTestClient, FakeChatModel, use_chat_models
from tests.hosted import ADA, FakeSignInService, hosted_app, hosted_browser, sign_in
from tests.two_developers import engine_of

BO = {**ADA, "sub": "bo", "name": "Bo Example", "email": "bo@example.com"}
PER_MINUTE = 10


class Site:
    """The hosted site, and one browser for each sign-in."""

    def __init__(self, app: FastAPI, service: FakeSignInService, first: CsrfTestClient) -> None:
        self.model = FakeChatModel(answer=QUESTIONS)
        self.first = first
        self._app, self._service = app, service
        meter = app.state.chat_models.meter
        use_chat_models(first, self.model, choices=(ANTHROPIC,), meter=meter)

    @property
    def engine(self) -> Engine:
        return engine_of(self.first)

    def browser_of(self, person: dict[str, Any], *, prove: bool = False) -> CsrfTestClient:
        browser = hosted_browser(self._app)
        browser.portal = self.first.portal
        assert sign_in(browser, self._service, person, prove=prove).status_code == 303
        return browser

    def id_of(self, person: dict[str, Any]) -> int:
        with Session(self.engine) as session:
            query = select(Account.developer_id).where(Account.subject == person["sub"])
            return session.exec(query).one()

    def charged(self) -> dict[int | None, int]:
        """The number of calls in the ledger for each developer."""
        with Session(self.engine) as session:
            return Counter(entry.developer_id for entry in session.exec(select(LedgerEntry)))


@pytest.fixture
def site(database_url: str) -> Iterator[Site]:
    service = FakeSignInService()
    app = hosted_app(database_url, service)
    with hosted_browser(app) as first:
        yield Site(app, service, first)


def ask(browser: CsrfTestClient, **options: Any) -> httpx2.Response:
    return browser.post(QUESTIONS_URL, json=CLINIC, **options)


def refusal(answer: httpx2.Response) -> str | None:
    assert answer.status_code == 200, answer.text
    unavailable = answer.json()["ai_unavailable"]
    return unavailable and unavailable["reason"]


def test_the_decided_budget_holds_without_any_setting(site: Site) -> None:
    assert site._app.state.chat_models.meter._ledger.budget == DECIDED  # pyright: ignore[reportPrivateUsage]


def test_a_call_is_the_signed_in_developers_whoever_the_request_names(site: Site) -> None:
    ada, bo = site.browser_of(dict(ADA)), site.browser_of(BO)
    others = str(site.id_of(dict(ADA)))

    bo.cookies.set("developer_id", others)

    ask(bo, params={"developer_id": others}, headers={"X-Developer-Id": others})
    ask(ada)

    assert site.charged() == {site.id_of(dict(ADA)): 1, site.id_of(BO): 1}


def test_the_limit_of_a_minute_is_the_developers_in_all_their_browsers(site: Site) -> None:
    ada, bo = site.browser_of(dict(ADA)), site.browser_of(BO)
    for _ in range(PER_MINUTE):
        assert refusal(ask(ada)) is None

    assert refusal(ask(ada)) == TOO_MANY_REQUESTS
    assert refusal(ask(site.browser_of(dict(ADA)))) == TOO_MANY_REQUESTS  # signed in again
    assert refusal(ask(bo)) is None
    assert site.charged() == {site.id_of(dict(ADA)): PER_MINUTE, site.id_of(BO): 1}


def test_signing_up_again_after_a_deletion_gives_no_new_allowance(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    ada = site.browser_of(dict(ADA))
    for _ in range(PER_MINUTE):
        assert refusal(ask(ada)) is None
    ada.cookies.clear()
    ada = site.browser_of(dict(ADA), prove=True)
    assert ada.post("/account/deletion", data={"confirmation": "delete everything"}).is_success
    with Session(site.engine) as session:
        (kept,) = set(session.exec(select(LedgerEntry.email_fingerprint)))
    assert kept

    again = {**ADA, "sub": "ada-again"}
    assert refusal(ask(site.browser_of(again))) == TOO_MANY_REQUESTS
    assert refusal(ask(site.browser_of(BO))) is None

    assert site.charged() == {site.id_of(again): PER_MINUTE, site.id_of(BO): 1}
    assert kept not in caplog.text


def test_an_allowance_is_the_developers_in_all_their_browsers(site: Site) -> None:
    ada, bo = site.browser_of(dict(ADA)), site.browser_of(BO)
    ask(ada)
    with Session(site.engine) as session:
        entry = session.exec(select(LedgerEntry)).one()
        entry.cost = cast(Decimal, DECIDED.developer_day)
        session.add(entry)
        session.commit()

    for browser in (ada, site.browser_of(dict(ADA))):
        assert "your AI allowance for today is used up" in str(refusal(ask(browser)))
    assert refusal(ask(bo)) is None


def test_without_a_session_nothing_is_paid(site: Site) -> None:
    ada = site.browser_of(dict(ADA))
    ada.post("/auth/logout", follow_redirects=False)

    for browser in (site.first, ada):
        assert ask(browser).status_code == 401

    assert (site.charged(), site.model.received) == ({}, [])


def test_neither_a_refusal_nor_a_broken_ledger_names_anyone_in_the_log(
    site: Site, caplog: pytest.LogCaptureFixture
) -> None:
    private = {**ADA, "sub": "ada-subject", "email": "ada-email@example.com"}
    ada = site.browser_of(private)
    caplog.set_level(logging.DEBUG)
    for _ in range(PER_MINUTE):
        ask(ada)
    assert refusal(ask(ada)) == TOO_MANY_REQUESTS
    with site.engine.begin() as connection:
        connection.execute(text("ALTER TABLE paid_call RENAME TO paid_call_away"))

    answer = ask(ada)

    assert refusal(answer) == UNCHECKED
    logged = caplog.text
    assert "not in the ledger" in logged
    for secret in ("ada-subject", "ada-email", "Ada Example", CLINIC["goal"]):
        assert secret not in logged
        assert secret not in answer.json()["ai_unavailable"]["reason"]
