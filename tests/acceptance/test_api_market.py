"""JSON API, market demand, target companies, product needs and a roadmap's own settings
(#259), through the HTTP seam."""

from collections.abc import Callable
from datetime import date
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.domain.gap import Gap
from app.domain.market import PostSearch
from app.domain.product_needs import ProductNeedsAnswer
from app.domain.replan import Shifts
from app.models import MarketSnapshot, PathVersion, ProductNeeds, Roadmap
from app.roadmaps import PRIORITY_TRIES, Roadmaps
from tests.acceptance.test_api_free_text_goals import (
    AI_ERRORS,
    ANTHROPIC,
    CLINIC,
    FREE_TEXT,
    OPENAI,
    WritesMeanwhile,
)
from tests.acceptance.test_api_roadmaps import (
    PYTHON_BACKEND,
    ROADMAPS,
    make_roadmap,
    problem_type,
    skill_ids,
)
from tests.acceptance.test_cap_gap import DOCKER, FASTAPI, GIT, POSTGRESQL, REDIS
from tests.acceptance.test_cap_profile import choose_developer, create_developer
from tests.conftest import (
    FakeChatModel,
    FakeMarketSearch,
    FakePostReader,
    demand_readings,
    hiring_page_results,
    job_post_results,
    server_error,
    use_chat_models,
    use_market_search,
)
from tests.databases import write_at_once

DEMAND = {"Docker": 21, "Redis": 16}


def with_market(client: TestClient, posts: int = 26) -> tuple[str, FakeMarketSearch]:
    """A role roadmap, with a search that finds `posts` posts read by keyword."""
    url = make_roadmap(client)
    search = FakeMarketSearch(job_post_results(posts, DEMAND))
    use_market_search(client, search)
    return url, search


def with_project(client: TestClient) -> str:
    """A roadmap to build something, on the closest template: no chat model answered."""
    create_developer(client)
    made = client.post(FREE_TEXT, json=CLINIC)
    assert made.status_code == 201, made.text
    return made.headers["location"]


def assert_not_found(response: Any, kind: str = "not-found") -> None:
    assert (response.status_code, problem_type(response)) == (404, kind)


def test_a_role_roadmap_has_no_snapshot_before_the_first_check(client: TestClient) -> None:
    url, search = with_market(client)

    market = client.get(f"{url}/market").json()

    assert market == {
        "search_on": True,
        "needs_refresh": True,
        "target_domain": None,
        "minimum_posts": 20,
        "minimum_is_default": True,
        "snapshot": None,
        "suggestions": [],
        "target_companies": [],
        "shared_domain": None,
    }
    assert search.searches == []


def test_a_malformed_link_costs_one_post_and_not_the_market_check(client: TestClient) -> None:
    url, search = with_market(client)
    search.results[3]["url"] = "https://[boards.greenhouse.io/company3/jobs/3"

    snapshot = client.post(f"{url}/market").json()["snapshot"]

    assert len(snapshot["posts"]) == 25


def test_a_market_check_is_stored_and_orders_the_path(client: TestClient, today: date) -> None:
    url, _ = with_market(client)
    use_chat_models(client, FakePostReader(by_post=demand_readings(26, DEMAND)))
    assert skill_ids(client.get(f"{url}/path").json()["steps"])[0] == GIT

    checked = client.post(f"{url}/market")

    assert checked.status_code == 200, checked.text
    market = checked.json()
    assert (market.pop("ai_unavailable"), market.pop("model_switch")) == (None, None)
    assert client.get(f"{url}/market").json() == market
    snapshot = market["snapshot"]
    assert (snapshot["taken_on"], snapshot["age_days"], snapshot["is_old"]) == (
        "2026-12-07",
        0,
        False,
    )
    assert (snapshot["query"], snapshot["orders_path"]) == ("Python backend remote", True)
    assert snapshot["skills"][0] == {
        "skill": {"skill_id": DOCKER, "custom_skill_id": None, "label": "Docker"},
        "required": 21,
        "nice_to_have": 0,
        "demand": 21.0,
        "percent": 81,
    }
    assert len(snapshot["posts"]) == 26
    assert snapshot["posts"][0]["url"].startswith("https://boards.greenhouse.io/")
    assert market["suggestions"] == [
        {
            "skill": {"name": "Redis", "skill_id": REDIS, "custom_skill_id": None},
            "posts": 16,
            "percent": 62,
            "companies": [],
        }
    ]
    path = client.get(f"{url}/path").json()
    assert (path["version"], skill_ids(path["steps"])[0]) == (2, DOCKER)


@pytest.mark.parametrize("source", ["market", "product-needs"])
def test_a_page_read_as_soon_as_an_answer_is_stored_leaves_its_reasons_in_the_path(
    client: TestClient, source: str
) -> None:
    """The header re-plans too: it must never find the answer without the path it gives."""
    if source == "market":
        url, _ = with_market(client)
        use_chat_models(client, FakePostReader(by_post=demand_readings(26, DEMAND)))
        table, reason = MarketSnapshot, "market demand"
    else:
        url = with_project(client)
        use_chat_models(client, FakeChatModel(answer=ProductNeedsAnswer(needs=["PostgreSQL"])))
        table, reason = ProductNeeds, "product needs"
    client.get(f"{url}/path")
    engine = cast(FastAPI, client.app).state.engine
    read: list[int] = []

    def read_the_header(_: Session) -> None:
        with Session(engine) as other:
            stored = other.exec(select(table)).first()
        if stored is not None and not read:
            read.append(0)  # the requests below commit too
            read[0] = client.get("/api/v1/header").status_code

    event.listen(Session, "after_commit", read_the_header)
    try:
        assert client.post(f"{url}/{source}").status_code == 200
    finally:
        event.remove(Session, "after_commit", read_the_header)

    assert read == [200]
    path = client.get(f"{url}/path").json()
    assert path["version"] == 2
    assert any(reason in change["reason"] for change in path["changes"])


def test_an_answer_that_never_plans_first_is_kept_without_its_reasons(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was paid for: another request that stores the next version each time costs only the
    reasons, and the path still follows the answer."""
    url, _ = with_market(client)
    use_chat_models(client, FakePostReader(by_post=demand_readings(26, DEMAND)))
    client.get(f"{url}/path")
    planned_now, lost = Roadmaps._planned_now, []

    def beaten(
        self: Roadmaps, roadmap: Roadmap, shifts: Callable[[Gap], Shifts] | None = None
    ) -> PathVersion | None:
        if shifts is None:
            return planned_now(self, roadmap)
        lost.append(1)
        self.session.rollback()
        return None

    monkeypatch.setattr(Roadmaps, "_planned_now", beaten)

    assert client.post(f"{url}/market").status_code == 200

    assert len(lost) == PRIORITY_TRIES
    assert len(client.get(f"{url}/market").json()["snapshot"]["posts"]) == 26
    path = client.get(f"{url}/path").json()
    assert (path["version"], skill_ids(path["steps"])[0]) == (2, DOCKER)
    assert not any("market demand" in change["reason"] for change in path["changes"])


def test_a_stored_snapshot_stays_readable_without_a_search_key(client: TestClient) -> None:
    url, _ = with_market(client)
    client.post(f"{url}/market")
    use_market_search(client, None)

    read = client.get(f"{url}/market").json()
    checked = client.post(f"{url}/market")

    assert read["search_on"] is False
    assert len(read["snapshot"]["posts"]) == 26
    assert checked.status_code == 200
    assert checked.json() == {**read, "ai_unavailable": None, "model_switch": None}


@pytest.mark.parametrize("error", [TimeoutError(), RuntimeError("raw provider text")])
def test_a_failed_search_keeps_the_snapshot_and_the_path_and_says_so(
    client: TestClient, error: Exception
) -> None:
    url, search = with_market(client)
    client.post(f"{url}/target-companies", json={"name": "CareLink"})
    client.post(f"{url}/market")
    before, path = client.get(f"{url}/market").json(), client.get(f"{url}/path").json()
    search.error = error

    failed = client.post(f"{url}/market")

    assert failed.status_code == 200
    assert failed.json()["ai_unavailable"] == {"reason": "search unavailable"}
    assert failed.json()["snapshot"] == before["snapshot"]
    assert [c["status"] for c in failed.json()["target_companies"]] == ["failed"]
    assert "raw provider text" not in failed.text
    assert client.get(f"{url}/path").json() == path


def test_posts_the_ai_cannot_read_are_counted_by_keyword_and_the_answer_says_so(
    client: TestClient,
) -> None:
    url, _ = with_market(client)
    use_chat_models(client, FakeChatModel(error=server_error()))

    market = client.post(f"{url}/market").json()

    assert market["snapshot"]["skills"][0]["required"] == 21
    assert market["ai_unavailable"]["reason"] == "AI unavailable: counted by keyword match"


def test_posts_read_by_another_model_than_the_preferred_one_say_so(client: TestClient) -> None:
    url, _ = with_market(client)
    use_chat_models(
        client, FakePostReader(), FakePostReader(error=server_error()), choices=(ANTHROPIC, OPENAI)
    )
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    market = client.post(f"{url}/market").json()

    assert market["ai_unavailable"] is None
    assert market["model_switch"]["first"]["name"] == OPENAI.name
    assert market["model_switch"]["answered_by"]["name"] == ANTHROPIC.name


def test_no_connection_or_write_is_held_while_the_market_is_searched(client: TestClient) -> None:
    url, found = with_market(client)
    engine = cast(FastAPI, client.app).state.engine
    held: list[int] = []

    async def search(asked: PostSearch) -> object:
        write_at_once(engine)
        held.append(engine.pool.checkedout())
        return await found(asked)

    use_market_search(client, search)

    assert client.post(f"{url}/market").json()["snapshot"] is not None
    assert set(held) == {0}


def test_the_minimum_sample_decides_whether_the_market_orders_the_path(client: TestClient) -> None:
    url, _ = with_market(client)
    client.post(f"{url}/market")

    raised = client.put(f"{url}/market/minimum", json={"posts": 30})
    refused = [client.put(f"{url}/market/minimum", json={"posts": n}) for n in (9, 51, "20")]

    assert (raised.json()["minimum_posts"], raised.json()["minimum_is_default"]) == (30, False)
    assert raised.json()["snapshot"]["orders_path"] is False
    assert "below your minimum of 30" in raised.json()["snapshot"]["notice"]
    assert [response.status_code for response in refused] == [422, 422, 422]
    assert skill_ids(client.get(f"{url}/path").json()["steps"])[0] == GIT


def test_target_companies_are_added_searched_and_removed(client: TestClient) -> None:
    url, search = with_market(client)
    search.by_query = {"CareLink": hiring_page_results("CareLink", 2, ["Docker"])}
    companies = f"{url}/target-companies"

    added = client.post(
        companies,
        json={"name": " CareLink ", "domain": "HealthTech", "board": "jobs.lever.co/carelink"},
    )
    again = client.post(companies, json={"name": "care-link", "domain": "fintech"})
    searches = len(search.searches)
    client.post(f"{url}/market")
    (found,) = client.get(companies).json()

    assert (added.status_code, again.status_code, searches) == (201, 200, 0)
    assert added.json() == {
        "id": added.json()["id"],
        "name": "CareLink",
        "domain": "healthtech",
        "board": "carelink",
        "status": "pending",
        "posts": [],
        "skills": [],
    }
    assert again.json() == added.json()  # kept as it is
    assert (found["status"], len(found["posts"])) == ("found", 2)
    assert [(s["skill"]["skill_id"], s["posts"]) for s in found["skills"]] == [(DOCKER, 2)]
    assert client.get(f"{url}/market").json()["target_companies"] == [found]
    assert client.delete(f"{companies}/{found['id']}").status_code == 204
    assert client.get(companies).json() == []
    assert_not_found(client.delete(f"{companies}/{found['id']}"))


def test_a_sixth_target_company_is_a_conflict_and_a_shared_domain_is_suggested(
    client: TestClient,
) -> None:
    url, _ = with_market(client)
    for number in range(5):
        client.post(
            f"{url}/target-companies", json={"name": f"Company {number}", "domain": "fintech"}
        )

    sixth = client.post(f"{url}/target-companies", json={"name": "CareLink"})

    assert (sixth.status_code, problem_type(sixth)) == (409, "too-many-target-companies")
    market = client.get(f"{url}/market").json()
    assert (len(market["target_companies"]), market["shared_domain"]) == (5, "fintech")


@pytest.mark.parametrize(
    ("company", "location"),
    [
        ({"name": " "}, "body.name"),
        ({"name": "x" * 61}, "body.name"),
        ({"name": "Care\x00Link"}, "body.name"),
        ({"name": "CareLink", "domain": "x" * 41}, "body.domain"),
        ({"name": "CareLink", "board": "https://example.com/carelink"}, "body.board"),
    ],
)
def test_a_refused_target_company_names_its_field(
    client: TestClient, company: dict[str, str], location: str
) -> None:
    url, _ = with_market(client)

    refused = client.post(f"{url}/target-companies", json=company)

    assert (refused.status_code, problem_type(refused)) == (422, "invalid-request")
    assert [error["location"] for error in refused.json()["errors"]] == [location]
    assert client.get(f"{url}/target-companies").json() == []


def test_a_new_target_domain_asks_for_a_new_market_check(client: TestClient) -> None:
    url, _ = with_market(client)
    client.post(f"{url}/market")
    assert client.get(f"{url}/market").json()["needs_refresh"] is False

    changed = client.put(f"{url}/target-domain", json={"target_domain": " FinTech "})
    refused = client.put(f"{url}/target-domain", json={"target_domain": "x" * 41})
    market = client.get(f"{url}/market").json()
    stale = market["needs_refresh"]
    cleared = client.put(f"{url}/target-domain", json={"target_domain": None})

    assert changed.json()["target_domain"] == "fintech"
    assert market["target_domain"] == "fintech"  # which domain needs the check, in one answer
    assert (refused.status_code, stale) == (422, True)
    assert cleared.json()["target_domain"] is None


def test_the_buffer_moves_the_learning_deadline(client: TestClient, today: date) -> None:
    url = make_roadmap(client)
    client.put("/api/v1/profile/runway", json={"duration": "20 weeks"})

    default = client.get(f"{url}/buffer").json()
    changed = client.put(f"{url}/buffer", json={"weeks": 2})
    refused = [client.put(f"{url}/buffer", json={"weeks": weeks}) for weeks in (-1, 53, "2", None)]

    assert default == {
        "weeks": 8,
        "is_default": True,
        "kind": "job-search",
        "learning_deadline": "2027-03-01",
    }
    assert changed.json() == {
        "weeks": 2,
        "is_default": False,
        "kind": "job-search",
        "learning_deadline": "2027-04-12",
    }
    assert {response.status_code for response in refused} == {422}
    assert client.get(f"{url}/path").json()["learning_deadline"] == "2027-04-12"


def test_product_needs_are_ranked_stored_and_order_the_path(client: TestClient) -> None:
    url = with_project(client)
    before = client.get(f"{url}/product-needs").json()
    use_chat_models(
        client, FakeChatModel(answer=ProductNeedsAnswer(needs=["FastAPI", "PostgreSQL", "Stripe"]))
    )

    ranked = client.post(f"{url}/product-needs")

    description = "A booking app with a FastAPI backend"
    assert before == {
        "description": description,
        "ranked_for": None,
        "needs_refresh": True,
        "ranking": [],
        "suggestions": [],
    }
    assert ranked.status_code == 200, ranked.text
    needs = ranked.json()
    assert (needs.pop("ai_unavailable"), needs.pop("model_switch")) == (None, None)
    assert client.get(f"{url}/product-needs").json() == needs
    assert (needs["ranked_for"], needs["needs_refresh"]) == (description, False)
    assert [skill["skill_id"] for skill in needs["ranking"]] == [FASTAPI, POSTGRESQL]
    assert needs["suggestions"] == [{"name": "Stripe", "skill_id": None, "custom_skill_id": None}]


@pytest.mark.parametrize("error", AI_ERRORS)
def test_a_failed_ranking_keeps_the_earlier_one_and_says_so(
    client: TestClient, error: Callable[[], Exception]
) -> None:
    url = with_project(client)
    use_chat_models(client, FakeChatModel(answer=ProductNeedsAnswer(needs=["FastAPI"])))
    client.post(f"{url}/product-needs")
    before, path = client.get(f"{url}/product-needs").json(), client.get(f"{url}/path").json()
    use_chat_models(client, FakeChatModel(error=error()))

    failed = client.post(f"{url}/product-needs")

    assert failed.status_code == 200
    needs = failed.json()
    assert needs.pop("ai_unavailable")["reason"]
    assert needs.pop("model_switch") is None
    assert needs == before
    assert client.get(f"{url}/path").json() == path


def test_needs_ranked_by_another_model_than_the_preferred_one_say_so(client: TestClient) -> None:
    url = with_project(client)
    use_chat_models(
        client,
        FakeChatModel(answer=ProductNeedsAnswer(needs=["FastAPI"])),
        FakeChatModel(error=server_error()),
        choices=(ANTHROPIC, OPENAI),
    )
    client.put("/api/v1/profile/preferred-model", json={"preferred_model": OPENAI.name})

    needs = client.post(f"{url}/product-needs").json()

    assert needs["ai_unavailable"] is None
    assert needs["model_switch"]["first"]["name"] == OPENAI.name
    assert needs["model_switch"]["answered_by"]["name"] == ANTHROPIC.name


def test_a_new_project_description_asks_for_a_new_ranking(client: TestClient) -> None:
    url = with_project(client)
    model = FakeChatModel(answer=ProductNeedsAnswer(needs=["FastAPI"]))
    use_chat_models(client, model)
    client.post(f"{url}/product-needs")
    asked = len(model.received)

    changed = client.put(f"{url}/product-needs/description", json={"description": "A  shop"})
    refused = client.put(f"{url}/product-needs/description", json={"description": " "})

    assert (changed.json()["description"], changed.json()["needs_refresh"]) == ("A shop", True)
    assert len(model.received) == asked
    assert refused.json()["errors"][0]["location"] == "body.description"


def test_no_connection_or_write_is_held_while_the_needs_are_ranked(client: TestClient) -> None:
    url = with_project(client)
    model = WritesMeanwhile(answer=ProductNeedsAnswer(needs=["FastAPI"]), app=client.app)
    use_chat_models(client, model)

    assert client.post(f"{url}/product-needs").json()["ai_unavailable"] is None
    assert set(model.held) == {0}


def test_each_goal_has_only_the_priority_source_it_follows(client: TestClient) -> None:
    project = with_project(client)
    role = client.post(ROADMAPS, json=PYTHON_BACKEND).headers["location"]
    company = {"name": "CareLink"}

    assert_not_found(client.get(f"{project}/market"), "no-market")
    assert_not_found(client.post(f"{project}/market"), "no-market")
    assert_not_found(client.post(f"{project}/target-companies", json=company), "no-market")
    assert_not_found(client.get(f"{role}/product-needs"), "no-product-needs")
    assert_not_found(client.post(f"{role}/product-needs"), "no-product-needs")


def test_another_developers_roadmaps_are_not_found_and_stay_as_they_are(
    client: TestClient,
) -> None:
    url, search = with_market(client)
    company = client.post(f"{url}/target-companies", json={"name": "CareLink"}).json()
    project = client.post(FREE_TEXT, json=CLINIC).headers["location"]
    role = client.get(url).json()
    create_developer(client, "Grace Example", "grace@example.com")
    model = FakeChatModel(answer=ProductNeedsAnswer(needs=["FastAPI"]))
    use_chat_models(client, model)
    own = client.post(ROADMAPS, json=PYTHON_BACKEND).headers["location"]
    client.post(f"{own}/target-companies", json={"name": "Pulsewise"})

    for refused in (
        client.get(f"{url}/market"),
        client.post(f"{url}/market"),
        client.put(f"{url}/market/minimum", json={"posts": 30}),
        client.get(f"{url}/target-companies"),
        client.post(f"{url}/target-companies", json={"name": "Pulsewise"}),
        client.delete(f"{url}/target-companies/{company['id']}"),
        client.delete(f"{own}/target-companies/{company['id']}"),  # theirs, by our roadmap
        client.put(f"{url}/target-domain", json={"target_domain": "fintech"}),
        client.get(f"{url}/buffer"),
        client.put(f"{url}/buffer", json={"weeks": 2}),
        client.get(f"{project}/product-needs"),
        client.post(f"{project}/product-needs"),
        client.put(f"{project}/product-needs/description", json={"description": "A shop"}),
    ):
        assert_not_found(refused)

    assert (search.searches, model.received) == ([], [])  # nothing was paid for
    assert [c["name"] for c in client.get(f"{own}/target-companies").json()] == ["Pulsewise"]
    choose_developer(client)
    assert client.get(url).json() == role
    assert client.get(f"{url}/target-companies").json() == [company]


def test_a_target_company_is_not_found_under_another_roadmap(client: TestClient) -> None:
    url, _ = with_market(client)
    company = client.post(f"{url}/target-companies", json={"name": "CareLink"}).json()
    other = client.post(ROADMAPS, json={"template_id": "ai-engineer"}).headers["location"]

    assert_not_found(client.delete(f"{other}/target-companies/{company['id']}"))
    assert client.get(f"{url}/target-companies").json() == [company]
