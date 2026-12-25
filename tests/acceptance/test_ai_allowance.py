"""How much of their AI allowance a developer has used, on the profile page and in the API, and
what error reporting is told when the site's budget runs out (#261)."""

import json
import re
from datetime import date
from decimal import Decimal

import sentry_sdk
from pydantic import SecretStr

from app.config import Settings
from app.domain.budget import Period, SiteWarning
from app.llm.asking import AIRequest
from app.llm.paid_calls import PaidCall
from tests.acceptance.test_ai_budget import Start
from tests.acceptance.test_ai_budget import start as start  # a fixture
from tests.acceptance.test_api_free_text_goals import CLINIC, QUESTIONS_URL
from tests.acceptance.test_cap_profile import create_developer
from tests.acceptance.test_hosted_ai_budget import BO, Site
from tests.acceptance.test_hosted_ai_budget import site as site  # a fixture
from tests.conftest import CsrfTestClient, FakeSentryTransport
from tests.hosted import ADA
from tests.unit.test_error_reporting import FAKE_DSN

ALLOWANCE = "/api/v1/profile/ai-allowance"
OF_THE_ADDRESS = "It belongs to your email address, so earlier use with it counts too."


def shares(client: CsrfTestClient) -> dict[str, int]:
    answer = client.get(ALLOWANCE)
    assert answer.status_code == 200, answer.text
    return {use["period"]: use["percent_used"] for use in answer.json()["periods"]}


def card(client: CsrfTestClient) -> str | None:
    found = re.search(r'<details id="ai-allowance".*?</details>', client.get("/profile").text, re.S)
    return found and re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found[0]))


def test_each_developer_sees_only_their_own_use_in_percent(site: Site) -> None:
    ada, bo = site.browser_of(dict(ADA)), site.browser_of(BO)
    ledger = site._app.state.ledger  # pyright: ignore[reportPrivateUsage]
    ledger.reserve(PaidCall("x", "p", "m", Decimal("0.07")), AIRequest(site.id_of(dict(ADA))))

    assert shares(ada) == {"month": 20, "day": 35}
    assert shares(bo) == {"month": 0, "day": 0}
    page = card(ada)
    assert page is not None
    assert "35% used today" in page
    assert "20% used" in page
    assert "AI can also pause for everyone when the site's budget is used up." in page
    assert OF_THE_ADDRESS in page
    assert "Starts again on" in page
    assert not re.search(r"USD|\$|0\.\d", page)  # a percentage, not money
    assert "0% used" in (card(bo) or "")
    resets = {use["period"]: use["resets_on"] for use in ada.get(ALLOWANCE).json()["periods"]}
    now = ledger.clock()
    assert resets == {
        "month": Period.MONTH.next_start(now).isoformat(),
        "day": Period.DAY.next_start(now).isoformat(),
    }


def test_a_new_account_after_a_deletion_shows_the_use_it_took_over(site: Site) -> None:
    ada = site.browser_of(dict(ADA), prove=True)
    ledger = site._app.state.ledger  # pyright: ignore[reportPrivateUsage]
    ledger.reserve(PaidCall("x", "p", "m", Decimal("0.07")), AIRequest(site.id_of(dict(ADA))))
    assert ada.post("/account/deletion", data={"confirmation": "delete everything"}).is_success

    again = site.browser_of({**ADA, "sub": "ada-again"})

    assert shares(again) == {"month": 20, "day": 35}
    assert "35% used today" in (card(again) or "")
    assert shares(site.browser_of(BO)) == {"month": 0, "day": 0}


def test_nobody_signed_in_learns_nothing(site: Site) -> None:
    assert site.first.get(ALLOWANCE).status_code == 401


def test_local_mode_without_an_allowance_shows_nothing(client: CsrfTestClient) -> None:
    create_developer(client)

    assert shares(client) == {}
    assert card(client) is None


def test_a_local_allowance_belongs_to_the_profile_not_to_an_address(start: Start) -> None:
    client = start(ai_allowance_day_usd="0.20").client
    create_developer(client)

    page = card(client)
    assert page is not None and "0% used today" in page
    assert OF_THE_ADDRESS not in page


def test_the_owner_gets_one_event_that_says_nothing_about_the_request(
    start: Start, settings: Settings, sentry_transport: FakeSentryTransport
) -> None:
    settings.sentry_dsn = SecretStr(FAKE_DSN)
    client = start(site_budget_day_usd="0.000001").client
    create_developer(client)
    for _ in range(2):
        assert client.post(QUESTIONS_URL, json=CLINIC).json()["ai_unavailable"]
    client.__exit__(None, None, None)  # the app stops only after the look has ended
    sentry_sdk.flush()

    (event,) = sentry_transport.events
    assert event["message"] == SiteWarning(Period.DAY, date.min, Decimal(0), 100).text
    assert event["level"] == "warning"
    assert event["fingerprint"][0::3] == ["site-budget", "0.000001"]
    assert not {"request", "user", "transaction", "extra", "contexts"} & event.keys()
    assert not event.get("breadcrumbs", {}).get("values")
    assert "example.com" not in json.dumps(event)
