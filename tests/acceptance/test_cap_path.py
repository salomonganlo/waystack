"""Capability 3 — learning path, over the JSON API (TestClient + temporary SQLite)."""

from datetime import date, timedelta
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState
from sqlmodel import Session, col, select

from app.domain.enrichment import TextSource
from app.domain.market import PostSearch
from app.domain.product_needs import ProductNeedsAnswer
from app.domain.profile import GoalType, Level
from app.models import PathVersion, Roadmap, RoadmapTarget, Step, TargetCompany
from tests.acceptance.test_cap_gap import (
    AI_CODING,
    API,
    DOCKER,
    FASTAPI,
    GIT,
    JAVASCRIPT,
    KUBERNETES,
    NEXT_JS,
    NODE_JS,
    POSTGRESQL,
    PYTHON,
    REDIS,
    REST_API,
    ROADMAPS,
    SQL,
    add_to_gap,
    by_skill,
    check_market,
    choose_template,
    demand_of,
    exclude,
    gap_of,
    suggestions,
    undo,
)
from tests.acceptance.test_cap_profile import (
    DOMAINS,
    RUNWAY,
    add_custom_skill,
    add_domain,
    add_graph_skill,
    confirm,
    create_developer,
    errors_of,
    later_today,
    profile_skills,
    set_runway,
)
from tests.conftest import (
    TODAY,
    FakeChatModel,
    FakeMarketSearch,
    hiring_page_results,
    job_post_results,
    use_chat_models,
    use_market_search,
)

FREE_TEXT = f"{ROADMAPS}/free-text"


def open_python_backend(client: TestClient, target_date: str | None = None) -> str:
    """A seeded profile (Python above target, SQL at it, Git below it) choosing the
    Python backend template at 10 hours a week, its first path planned; returns the
    roadmap's URL."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", 4)
    add_graph_skill(client, SQL, "Intermediate", 2)
    add_graph_skill(client, GIT, "Beginner", 1)
    add_custom_skill(client, "Rust", "Expert", 3)  # not a target: no step
    roadmap = choose_template(
        client,
        "python-backend",
        hours_per_week=10,
        target_date=target_date,
        preferred_format="reading",
    )
    path_of(client, roadmap)
    return roadmap


def open_free_text(client: TestClient, goal: str, goal_type: str, **answers: object) -> str:
    """The URL of a roadmap for a goal in the developer's own words, its path planned."""
    response = client.post(
        FREE_TEXT, json={"goal": goal, "goal_type": goal_type, "hours_per_week": 10, **answers}
    )
    assert response.status_code == 201, response.text
    path_of(client, response.headers["location"])
    return response.headers["location"]


def path_of(client: TestClient, roadmap: str) -> dict[str, Any]:
    response = client.get(f"{roadmap}/path")
    assert response.status_code == 200, response.text
    return response.json()


def order(client: TestClient, roadmap: str) -> list[int | str]:
    """The skills of the path's steps, in order."""
    return list(by_skill(path_of(client, roadmap)["steps"]))


def diff(path: dict[str, Any]) -> dict[int | str, tuple[str, str]]:
    """What changed from the version before: each step's skill → (kept / added / dropped,
    reason)."""
    return {skill: (row["kind"], row["reason"]) for skill, row in by_skill(path["changes"]).items()}


def reasons(client: TestClient, roadmap: str) -> dict[int | str, str]:
    return {skill: reason for skill, (_, reason) in diff(path_of(client, roadmap)).items()}


def stored_versions(client: TestClient, roadmap: str) -> list[list[int | None]]:
    """The stored path versions of a roadmap, each as its steps' graph skill ids."""
    with Session(cast(FastAPI, client.app).state.engine) as session:
        versions = session.exec(
            select(PathVersion)
            .where(PathVersion.roadmap_id == int(roadmap.rsplit("/", 1)[1]))
            .order_by(col(PathVersion.number))
        ).all()
        return [[step.skill_id for step in version.steps] for version in versions]


V1 = [GIT, API, REST_API, FASTAPI, POSTGRESQL, DOCKER, None]  # None: the baseline
WITHOUT_DOCKER = [GIT, API, REST_API, FASTAPI, POSTGRESQL, None]
V1_SKILLS = [GIT, API, REST_API, FASTAPI, POSTGRESQL, DOCKER, AI_CODING]  # as the API names them
STILL_NEEDED = ("kept", "still needed for your goal")


# --- The first path -----------------------------------------------------------------------------


def test_the_path_explains_its_steps_with_the_fixed_texts(client: TestClient) -> None:
    steps = by_skill(path_of(client, open_python_backend(client))["steps"])

    git, api, rest_api, fastapi = (steps[s] for s in (GIT, API, REST_API, FASTAPI))
    assert git["objective"].startswith("Build and explain Git features at Intermediate level")
    assert rest_api["checkpoint"].startswith(
        "Build a small project that uses REST API to implement one feature end to end"
    )
    assert api["why_now"] == "Needed before REST API"
    assert fastapi["resources"][0]["url"] == "https://fastapi.tiangolo.com/tutorial/"
    assert (rest_api["estimate_hours"], steps[DOCKER]["estimate_weeks"]) == (30, 1)


@pytest.mark.parametrize(
    ("target_date", "on_track"),
    [("2027-03-01", False), ("2027-03-15", True), (None, None)],
)
def test_the_path_has_its_expected_finish_date_and_whether_it_is_on_track(
    client: TestClient, today: date, target_date: str | None, on_track: bool | None
) -> None:
    path = path_of(client, open_python_backend(client, target_date))

    # 140 hours at 10 hours a week: 14 weeks from today.
    assert path["forecast"] == {"weeks": 14, "finish_date": "2027-03-15", "on_track": on_track}


def test_path_version_1_and_its_steps_are_stored(client: TestClient) -> None:
    roadmap_id = int(open_python_backend(client).rsplit("/", 1)[1])

    with Session(cast(FastAPI, client.app).state.engine) as session:
        roadmap = session.get(Roadmap, roadmap_id)
        assert roadmap is not None
        assert (roadmap.hours_per_week, roadmap.preferred_format) == (10, "reading")
        (version,) = session.exec(
            select(PathVersion).where(PathVersion.roadmap_id == roadmap_id)
        ).all()
        assert version.number == 1
        steps = session.exec(
            select(Step).where(Step.path_version_id == version.id).order_by(col(Step.position))
        ).all()

    assert [step.skill_id for step in steps] == V1
    git = steps[0]
    assert (git.position, git.current_level, git.target_level) == (1, "Beginner", "Intermediate")
    assert git.resources == [
        {"title": "Git official documentation", "url": "https://git-scm.com/doc"}
    ]
    assert (git.estimate_hours, git.estimate_weeks) == (20, 2)


def test_every_step_has_an_ai_pairing_tip_fixed_for_its_target_level(client: TestClient) -> None:
    steps = path_of(client, open_python_backend(client))["steps"]

    assert steps[0]["ai_pairing_tip"].startswith("Write your own attempt first")  # Intermediate
    assert steps[1]["ai_pairing_tip"].startswith("Ask your AI assistant to explain")  # Beginner
    assert all("AI help is allowed." in step["checkpoint"] for step in steps)


def test_reading_the_path_again_makes_no_new_version(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    path_of(client, roadmap)
    path = path_of(client, roadmap)

    assert stored_versions(client, roadmap) == [V1]
    assert (path["version"], path["changes"]) == (1, [])


# --- Re-planning: each change is one new version with its reasons -------------------------------


def test_excluding_a_skill_re_plans_into_one_new_version_with_its_diff(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    exclude(client, roadmap, DOCKER)

    path = path_of(client, roadmap)
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]
    assert path["version"] == 2
    assert diff(path) == {
        **dict.fromkeys([*V1_SKILLS[:5], AI_CODING], STILL_NEEDED),
        DOCKER: ("dropped", "excluded by you"),
    }


def test_adding_a_skill_re_plans_with_the_skill_added_by_you(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    add_to_gap(client, roadmap, "Elixir")

    path = path_of(client, roadmap)
    assert stored_versions(client, roadmap) == [V1, [*V1, None]]
    assert diff(path)["Elixir"] == ("added", "added by you")
    assert path["next_step_id"] == path["steps"][0]["id"]
    assert path["forecast"]["weeks"] == 15  # 140 + 10 hours at 10 a week


def test_adding_a_market_suggestion_re_plans_and_the_diff_says_it_was_added_by_you(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client, mentions={**DEMAND, "Redis": 16})
    check_market(client, roadmap)
    assert list(suggestions(client, roadmap)) == [REDIS]
    before = stored_versions(client, roadmap)

    add_to_gap(client, roadmap, "Redis")

    path = path_of(client, roadmap)
    assert len(stored_versions(client, roadmap)) == len(before) + 1
    assert diff(path)[REDIS] == ("added", "added by you")


def test_undoing_an_adjustment_re_plans_into_one_new_version(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    exclude(client, roadmap, DOCKER)
    path_of(client, roadmap)

    undo(client, roadmap, DOCKER)

    path = path_of(client, roadmap)
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1]
    assert path["version"] == 3
    assert diff(path)[DOCKER] == ("added", "needed for your goal")


def test_each_profile_change_re_plans_the_active_roadmap_into_one_new_version(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    docker = add_graph_skill(client, DOCKER, "Beginner", 1).headers["location"]  # at its target
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]

    client.put(docker, json={"level": "Expert", "years": 2})
    assert len(stored_versions(client, roadmap)) == 2  # still at target: no new version

    client.delete(docker)  # Docker below target again
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1]

    add_custom_skill(client, "Elixir", "Expert", 3)  # not in the goal: no new version
    assert len(stored_versions(client, roadmap)) == 3

    confirm(client, {"skill_id": DOCKER})  # from a GitHub import
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1, WITHOUT_DOCKER]

    path = path_of(client, roadmap)
    assert path["version"] == 4
    assert diff(path)[DOCKER] == ("dropped", "already at target level in your profile")


def test_confirming_several_detected_skills_at_once_makes_one_version_with_every_reason(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    confirm(
        client,
        {"skill_id": DOCKER},
        {"skill_id": GIT, "level": "Intermediate"},
        {"name": "Elixir", "level": "Advanced"},
    )

    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]
    changes = diff(path_of(client, roadmap))
    assert changes[DOCKER] == ("dropped", "already at target level in your profile")
    assert changes[GIT] == STILL_NEEDED  # already in the profile: skipped, kept at Beginner


def test_a_refused_bulk_confirm_writes_nothing_and_makes_no_version(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    before = profile_skills(client)

    response = confirm(client, {"skill_id": DOCKER}, {"skill_id": 999_999})

    assert list(errors_of(response)) == ["body.skills.1.skill_id"]
    assert profile_skills(client) == before
    assert stored_versions(client, roadmap) == [V1]


def test_a_graph_skill_added_to_the_gap_brings_new_implied_skills_with_their_reason(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    add_to_gap(client, roadmap, "Next.js")

    changes = diff(path_of(client, roadmap))
    assert changes[NEXT_JS] == ("added", "added by you")
    assert changes[NODE_JS] == ("added", "new implied skill for Next.js")
    assert changes[JAVASCRIPT] == ("added", "new implied skill for Node.js")


def test_reading_an_earlier_version_re_plans_nothing(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    exclude(client, roadmap, DOCKER)
    path_of(client, roadmap)

    earlier = client.get(f"{roadmap}/path/versions/1").json()

    assert list(by_skill(earlier["steps"])) == V1_SKILLS
    assert {step["status"] for step in earlier["steps"]} == {"pending"}
    assert len(stored_versions(client, roadmap)) == 2


def store_pre_baseline_path(client: TestClient, roadmap: str) -> None:
    """What a roadmap made before #106 left behind: no baseline step, and AI-written steps
    with no pairing tip and checkpoints that do not say AI help is allowed."""
    with Session(cast(FastAPI, client.app).state.engine) as session:
        version = session.exec(
            select(PathVersion).where(PathVersion.roadmap_id == int(roadmap.rsplit("/", 1)[1]))
        ).one()
        for step in version.steps:
            if step.skill_id is None:  # the baseline
                session.delete(step)
                continue
            step.text_source = step.resources_source = TextSource.AI
            step.checkpoint = f"Older AI checkpoint {step.position}."
            step.ai_tip = None
            session.add(step)
        session.commit()


def test_a_roadmap_from_before_the_baseline_has_fixed_tips_and_re_plans_to_add_it(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    store_pre_baseline_path(client, roadmap)

    path = path_of(client, roadmap)

    assert stored_versions(client, roadmap) == [V1[:-1], V1]
    assert diff(path) == {
        **dict.fromkeys(V1_SKILLS[:-1], STILL_NEEDED),
        AI_CODING: ("added", "needed for your goal"),
    }
    assert path["steps"][0]["ai_pairing_tip"].startswith("Write your own attempt first")
    assert path["steps"][0]["checkpoint"] == "Older AI checkpoint 1."  # the AI's text is kept


# --- Multiple roadmaps: one per goal, exactly one active, the profile shared --------------------


def listed(client: TestClient) -> dict[str, dict[str, Any]]:
    """The developer's roadmaps by URL, in the order of the list."""
    return {f"{ROADMAPS}/{row['id']}": row for row in client.get(ROADMAPS).json()}


def active_roadmap(client: TestClient) -> str:
    (active,) = [url for url, row in listed(client).items() if row["is_active"]]
    return active


def test_a_new_goal_opens_a_second_active_roadmap_and_keeps_the_first_intact(
    client: TestClient,
) -> None:
    first = open_python_backend(client)
    exclude(client, first, DOCKER)
    git = path_of(client, first)["next_step_id"]
    client.post(f"{first}/steps/{git}/completion")  # version 3
    before = path_of(client, first), gap_of(client, first)

    second = choose_template(client, "ai-engineer")

    assert second != first
    assert active_roadmap(client) == second
    assert (path_of(client, first), gap_of(client, first)) == before
    assert stored_versions(client, first) == [V1, WITHOUT_DOCKER, WITHOUT_DOCKER]  # no re-plan


def test_a_template_roadmap_made_by_a_concurrent_request_is_reopened_not_duplicated(
    client: TestClient,
) -> None:
    open_python_backend(client)
    app = cast(FastAPI, client.app)
    made: list[str] = []

    def other_request(state: ORMExecuteState) -> None:  # before the request's first write
        if not state.is_update or made:
            return
        with Session(app.state.engine) as other:
            roadmap = Roadmap(
                developer_id=1,
                goal_type=GoalType.ROLE,
                goal_text="AI engineer",
                template_id="ai-engineer",
                is_active=False,
                targets=[RoadmapTarget(skill_id=PYTHON, level=Level.INTERMEDIATE, priority=1)],
            )
            other.add(roadmap)
            other.commit()
            made.append(f"{ROADMAPS}/{roadmap.id}")

    event.listen(Session, "do_orm_execute", other_request)
    try:
        opened = choose_template(client, "ai-engineer")
    finally:
        event.remove(Session, "do_orm_execute", other_request)

    assert [opened] == made
    assert active_roadmap(client) == opened


def test_my_roadmaps_lists_each_goal_with_its_progress_last_update_and_the_active_one(
    client: TestClient,
) -> None:
    first = open_python_backend(client)
    client.post(f"{first}/steps/{path_of(client, first)['next_step_id']}/completion")
    second = choose_template(client, "ai-engineer")

    roadmaps = listed(client)

    assert list(roadmaps) == [second, first]  # the latest update first
    earlier, active = roadmaps[first], roadmaps[second]
    assert (earlier["goal"], earlier["is_active"]) == ("Python backend", False)
    assert (earlier["progress"]["done"], earlier["progress"]["total"]) == (1, 7)
    assert (active["goal"], active["is_active"]) == ("AI engineer", True)
    assert active["progress"]["done"] == 0
    assert date.fromisoformat(earlier["updated_at"][:10]) <= date.today() + timedelta(days=1)


def test_switching_back_shows_the_earlier_roadmap_as_it_was_left(client: TestClient) -> None:
    first = open_python_backend(client)
    before = path_of(client, first)
    choose_template(client, "ai-engineer")

    assert client.post(f"{first}/activation").status_code == 200

    assert active_roadmap(client) == first
    assert path_of(client, first) == before


def test_switching_back_re_plans_the_earlier_roadmap_against_the_profile_changed_since(
    client: TestClient,
) -> None:
    first = open_python_backend(client)
    choose_template(client, "ai-engineer")
    add_graph_skill(client, DOCKER, "Beginner", 1)  # re-plans only the active roadmap
    assert stored_versions(client, first) == [V1]

    client.post(f"{first}/activation")

    path = path_of(client, first)
    assert stored_versions(client, first) == [V1, WITHOUT_DOCKER]
    assert diff(path)[DOCKER] == ("dropped", "already at target level in your profile")


# --- Runway, learning deadline and the late steps (D28) ------------------------------------
# The python-backend path at 10 h/week: steps end after 20, 30, 60, 90, 120, 130 hours,
# that is in weeks 2, 3, 6, 9, 12, 13 from TODAY (7 Dec 2026).


def set_buffer(client: TestClient, roadmap: str, weeks: int) -> None:
    assert client.put(f"{roadmap}/buffer", json={"weeks": weeks}).status_code == 200


def deadline_of(client: TestClient, roadmap: str) -> dict[str, Any]:
    return client.get(f"{roadmap}/deadline").json()


def late_skills(client: TestClient, roadmap: str) -> list[int | str]:
    """The skills of the steps after the learning deadline, in path order."""
    late = deadline_of(client, roadmap)["late_step_ids"]
    steps = path_of(client, roadmap)["steps"]
    return [skill for skill, step in by_skill(steps).items() if step["id"] in late]


def test_a_project_roadmap_defaults_to_a_four_week_launch_buffer(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    set_runway(client, "6 months")
    roadmap = open_free_text(client, "Build a FastAPI service for my own product", "project")

    assert client.get(f"{roadmap}/buffer").json() == {
        "weeks": 4,
        "is_default": True,
        "kind": "launch",
        "learning_deadline": "2027-05-08",  # 180 days minus 4 weeks = day 152
    }


def test_clearing_the_runway_brings_back_the_target_date_behaviour(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client, "2027-03-01")
    set_runway(client, "6 months")
    assert deadline_of(client, roadmap)["learning_deadline"] == "2027-04-10"

    client.delete(RUNWAY)

    deadline = deadline_of(client, roadmap)
    assert (deadline["learning_deadline"], deadline["buffer"]) == ("2027-03-01", None)
    assert path_of(client, roadmap)["forecast"]["on_track"] is False


def test_a_path_that_fits_the_learning_deadline_has_no_late_step_and_no_shortfall(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    set_runway(client, "6 months")  # 17 weeks to the learning deadline; the path needs 14

    deadline = deadline_of(client, roadmap)

    assert path_of(client, roadmap)["forecast"]["on_track"] is True
    assert (deadline["late_step_ids"], deadline["shortfall"]) == ([], None)


def test_late_steps_stay_in_order_with_the_hours_that_would_fit(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    set_runway(client, "26 weeks")  # 182 days
    set_buffer(client, roadmap, 15)  # learning deadline after 77 days: 11 weeks

    assert order(client, roadmap) == V1_SKILLS
    # Weeks 12, 13 and 14 (the baseline step) pass week 11.
    assert late_skills(client, roadmap) == [POSTGRESQL, DOCKER, AI_CODING]
    # ceil(140 / 11) hours. One level down for the late steps leaves 90 + 10 + 10 + 10 =
    # 120 h, over the 110 h left.
    assert deadline_of(client, roadmap)["shortfall"] == {
        "hours_per_week": 13,
        "lower_level_fits": False,
    }


def test_the_shortfall_offers_a_lower_target_level_when_that_would_fit(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    # A profile at Beginner covers the baseline (the baseline cannot be excluded): 130 h
    # left, so one level down for the late steps is 110 h.
    add_custom_skill(client, AI_CODING, "Beginner", 1)
    set_runway(client, "26 weeks")
    set_buffer(client, roadmap, 15)  # learning deadline after 11 weeks, 110 h at 10 a week

    assert late_skills(client, roadmap) == [POSTGRESQL, DOCKER]
    assert deadline_of(client, roadmap)["shortfall"] == {
        "hours_per_week": 12,  # ceil(130 / 11)
        "lower_level_fits": True,
    }


def test_a_learning_deadline_in_the_past_has_every_step_late_and_no_hours_that_fit(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    set_runway(client, "4 weeks")
    set_buffer(client, roadmap, 8)

    assert late_skills(client, roadmap) == V1_SKILLS
    assert deadline_of(client, roadmap)["shortfall"]["hours_per_week"] is None


@pytest.mark.parametrize(
    ("day", "learning_over", "passed"),
    [
        (date(2027, 4, 10), False, False),  # the learning deadline itself: still learning time
        (date(2027, 4, 11), True, False),
        (date(2027, 6, 5), True, False),  # the runway's last day
        (date(2027, 6, 6), False, True),  # the runway has ended: its own notice instead
    ],
)
def test_past_the_learning_deadline_the_roadmap_says_only_the_buffer_is_left(
    client: TestClient, today: date, day: date, learning_over: bool, passed: bool
) -> None:
    """#247: between the learning deadline and the runway's end, learning time is over."""
    roadmap = open_python_backend(client)
    set_runway(client, "6 months")  # ends 5 Jun 2027; learning deadline 10 Apr 2027

    later_today(client, day)

    deadline = deadline_of(client, roadmap)
    assert (deadline["learning_over"], deadline["runway"]["passed"]) == (learning_over, passed)


def test_confirming_the_runway_measures_the_path_again(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)
    set_runway(client, "6 months")  # ends 5 Jun 2027
    later_today(client, date(2027, 6, 6))
    assert late_skills(client, roadmap) == V1_SKILLS

    client.post(f"{RUNWAY}/confirmation")

    # 180 days from 6 Jun 2027 is 3 Dec 2027; minus the 8-week job-search buffer.
    assert deadline_of(client, roadmap)["learning_deadline"] == "2027-10-08"
    assert late_skills(client, roadmap) == []  # 14 weeks of path fit again


# --- Target domain: the one domain a roadmap aims at, if any --------------------------------


def set_target_domain(client: TestClient, roadmap: str, domain: str | None) -> httpx2.Response:
    return client.put(f"{roadmap}/target-domain", json={"target_domain": domain})


def target_domain(client: TestClient, roadmap: str) -> str | None:
    return client.get(roadmap).json()["target_domain"]


@pytest.mark.parametrize(
    ("posted", "stored"),
    [
        ("fintech", "fintech"),
        ("  FinTech ", "fintech"),
        ("  Space   Tech ", "Space Tech"),
        ("  ", None),
    ],
    ids=["list", "list-ignoring-case", "free-text-trimmed", "blank"],
)
def test_a_target_domain_is_a_list_entry_or_trimmed_free_text(
    client: TestClient, posted: str, stored: str | None
) -> None:
    roadmap = open_python_backend(client)

    set_target_domain(client, roadmap, posted)

    assert target_domain(client, roadmap) == stored


def test_a_too_long_target_domain_is_refused_and_the_old_one_stays(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    set_target_domain(client, roadmap, "fintech")

    response = set_target_domain(client, roadmap, "x" * 41)

    assert list(errors_of(response)) == ["body.target_domain"]
    assert target_domain(client, roadmap) == "fintech"


def test_changing_domains_does_not_change_the_step_estimates_or_the_path_version(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    before = path_of(client, roadmap)

    set_target_domain(client, roadmap, "fintech")
    client.post(DOMAINS, json={"domain": "healthtech", "years": 9})
    set_target_domain(client, roadmap, "gaming")

    assert path_of(client, roadmap) == before


# --- Market snapshot: a role goal follows market demand (D30) ------------------------------
# Python backend at 10 h/week. Docker is asked for by 21 of 26 posts, PostgreSQL by 11,
# REST API by 5, FastAPI by 3, Git by 2; the template puts Git first.

DEMAND = {"Docker": 21, "PostgreSQL": 11, "REST API": 5, "FastAPI": 3, "Git": 2}
BY_DEMAND = [DOCKER, POSTGRESQL, API, REST_API, FASTAPI, GIT, AI_CODING]


def search_posts(
    client: TestClient, count: int = 26, mentions: dict[str, int] | None = None
) -> FakeMarketSearch:
    fake = FakeMarketSearch(job_post_results(count, DEMAND if mentions is None else mentions))
    use_market_search(client, fake)
    return fake


def market_of(client: TestClient, roadmap: str) -> dict[str, Any]:
    return client.get(f"{roadmap}/market").json()


def test_a_role_goal_with_enough_posts_follows_market_demand_parents_first(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client)

    snapshot = check_market(client, roadmap)["snapshot"]

    assert order(client, roadmap) == BY_DEMAND
    assert (snapshot["orders_path"], snapshot["notice"]) == (True, None)


def test_the_market_lists_the_posts_behind_the_numbers_and_each_skills_count_and_share(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client)

    snapshot = check_market(client, roadmap)["snapshot"]

    assert len(snapshot["posts"]) == 26
    assert snapshot["posts"][0] == {
        "company": "Company0",
        "title": "Backend Engineer company0",
        "site": "greenhouse.io",
        "published": None,
        "url": "https://boards.greenhouse.io/company0/jobs/0",
    }
    demand = demand_of(client, roadmap)
    assert (demand[DOCKER], demand[GIT]) == ((21, 0, 81), (2, 0, 8))


def test_with_fewer_posts_than_the_minimum_the_template_priority_stays_and_a_notice_says_so(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client, 15)

    snapshot = check_market(client, roadmap)["snapshot"]

    assert order(client, roadmap) == V1_SKILLS
    assert len(snapshot["posts"]) == 15  # still listed
    assert "15" in snapshot["notice"] and "minimum of 20" in snapshot["notice"]
    assert (snapshot["margin_points"], snapshot["highest_minimum"]) == (22, 15)


def set_minimum(client: TestClient, roadmap: str, posts: object) -> httpx2.Response:
    return client.put(f"{roadmap}/market/minimum", json={"posts": posts})


def test_a_lower_minimum_lets_fewer_posts_order_the_path_with_no_new_search(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    fake = search_posts(client, 15)
    check_market(client, roadmap)

    market = set_minimum(client, roadmap, 15).json()

    assert (market["minimum_posts"], market["snapshot"]["notice"]) == (15, None)
    assert order(client, roadmap) == BY_DEMAND
    assert len(fake.searches) == 3  # the three searches of the one check


@pytest.mark.parametrize("posts", [9, 51, "abc", "", -10, 20.5])
def test_a_minimum_outside_10_to_50_is_refused_and_nothing_changes(
    client: TestClient, posts: object
) -> None:
    roadmap = open_python_backend(client)

    assert list(errors_of(set_minimum(client, roadmap, posts))) == ["body.posts"]
    assert market_of(client, roadmap)["minimum_posts"] == 20


@pytest.mark.parametrize("posts", [10, 50])
def test_the_ends_of_the_minimum_range_are_accepted(client: TestClient, posts: int) -> None:
    roadmap = open_python_backend(client)

    assert set_minimum(client, roadmap, posts).json()["minimum_posts"] == posts


def thin_fintech(client: TestClient) -> FakeMarketSearch:
    """Fintech gives 4 posts, Space Tech 12, the role alone 26."""
    fake = FakeMarketSearch(
        job_post_results(26, DEMAND),
        by_query={
            "fintech": job_post_results(4, DEMAND, company="fin"),
            "Space Tech": job_post_results(12, DEMAND, company="space"),
        },
    )
    use_market_search(client, fake)
    return fake


def test_too_few_posts_for_the_target_domain_widen_to_domain_experience_then_the_role_alone(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_domain(client, "Space Tech", 3)
    set_target_domain(client, roadmap, "fintech")
    fake = thin_fintech(client)

    snapshot = check_market(client, roadmap)["snapshot"]

    assert (snapshot["scope"], snapshot["widened"]) == ("role alone", True)
    assert len(snapshot["posts"]) == 26
    assert fake.queries[::3] == [
        "Python backend fintech remote",
        "Python backend Space Tech remote",
        "Python backend remote",
    ]
    assert "the role alone" in snapshot["notice"] and "fintech" in snapshot["notice"]


def test_enough_posts_for_the_domain_experience_stop_the_widening_there(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_domain(client, "Space Tech", 3)
    set_target_domain(client, roadmap, "fintech")
    fake = thin_fintech(client)
    fake.by_query["Space Tech"] = job_post_results(22, DEMAND, company="space")

    snapshot = check_market(client, roadmap)["snapshot"]

    assert (snapshot["scope"], snapshot["widened"]) == ("domain experience", True)
    assert len(fake.searches) == 6


def test_a_domain_experience_that_is_the_target_domain_in_other_case_is_not_searched_twice(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_domain(client, "Space Tech", 3)
    set_target_domain(client, roadmap, "space  tech")
    fake = thin_fintech(client)
    fake.by_query = {"space tech": job_post_results(4, DEMAND, company="space")}

    check_market(client, roadmap)

    assert fake.queries[::3] == ["Python backend space tech remote", "Python backend remote"]


def test_a_search_that_needed_no_widening_has_no_notice(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    set_target_domain(client, roadmap, "fintech")
    fake = thin_fintech(client)
    fake.by_query["fintech"] = job_post_results(24, DEMAND, company="fin")

    snapshot = check_market(client, roadmap)["snapshot"]

    assert (snapshot["scope"], snapshot["widened"]) == ("target domain", False)
    assert snapshot["notice"] is None
    assert snapshot["query"] == "Python backend fintech remote"


def test_a_re_plan_reuses_the_stored_snapshot_with_no_new_search(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    fake = search_posts(client)
    check_market(client, roadmap)
    searches = len(fake.searches)

    add_graph_skill(client, DOCKER, "Beginner", 1)

    assert order(client, roadmap) == BY_DEMAND[1:]
    assert len(fake.searches) == searches


def test_a_refresh_searches_again_and_the_path_diff_says_how_demand_moved(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client)
    check_market(client, roadmap)
    assert reasons(client, roadmap)[DOCKER] == "market demand: in 81% of job posts"
    fake = search_posts(client, 26, {"Docker": 3, "PostgreSQL": 13, "Git": 26})

    check_market(client, roadmap)

    assert len(fake.searches) == 3
    assert order(client, roadmap) == [GIT, POSTGRESQL, DOCKER, API, REST_API, FASTAPI, AI_CODING]
    moved = reasons(client, roadmap)
    assert moved[DOCKER] == "market demand moved from 81% to 12% of job posts"
    assert moved[GIT] == "market demand moved from 8% to 100% of job posts"
    assert moved[POSTGRESQL] == "market demand moved from 42% to 50% of job posts"


def test_a_snapshot_is_old_after_30_days(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)
    search_posts(client)
    check_market(client, roadmap)

    later_today(client, TODAY + timedelta(days=30))
    assert market_of(client, roadmap)["snapshot"]["is_old"] is False
    later_today(client, TODAY + timedelta(days=31))
    old = market_of(client, roadmap)["snapshot"]

    assert (old["is_old"], old["age_days"]) == (True, 31)


def test_the_baseline_skill_joins_the_market_ranking_but_stays_at_beginner(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client, 26, {**DEMAND, AI_CODING: 26})

    check_market(client, roadmap)

    first = path_of(client, roadmap)["steps"][0]
    assert (first["skill"]["label"], first["target_level"]) == (AI_CODING, "Beginner")


# --- Target companies: up to 5 per roadmap, searched on their own hiring pages (#111) -------

TERRAFORM = 152


def add_company(
    client: TestClient, roadmap: str, name: str, domain: str | None = None, board: str | None = None
) -> httpx2.Response:
    return client.post(
        f"{roadmap}/target-companies", json={"name": name, "domain": domain, "board": board}
    )


def companies(client: TestClient, roadmap: str) -> dict[str, dict[str, Any]]:
    """The roadmap's target companies, by name."""
    return {row["name"]: row for row in client.get(f"{roadmap}/target-companies").json()}


def found_posts(client: TestClient, roadmap: str) -> dict[str, tuple[str, int]]:
    """Each target company's (status, number of posts)."""
    return {
        name: (row["status"], len(row["posts"])) for name, row in companies(client, roadmap).items()
    }


def remove_company(client: TestClient, roadmap: str, name: str) -> None:
    company = companies(client, roadmap)[name]["id"]
    assert client.delete(f"{roadmap}/target-companies/{company}").status_code == 204


FIVE = ["CareLink", "Pulsewise", "Medly", "Nordbank", "Shipfast"]


def test_a_removed_company_makes_room_and_one_named_again_takes_none(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    for name in FIVE:
        assert add_company(client, roadmap, name).status_code == 201

    assert add_company(client, roadmap, "care-link").status_code == 200  # named already
    assert add_company(client, roadmap, "Sixth Co").status_code == 409
    assert list(companies(client, roadmap)) == FIVE
    remove_company(client, roadmap, "Medly")
    assert add_company(client, roadmap, "Sixth Co").status_code == 201
    assert list(companies(client, roadmap)) == [
        "CareLink",
        "Pulsewise",
        "Nordbank",
        "Shipfast",
        "Sixth Co",
    ]


def search_companies(client: TestClient) -> FakeMarketSearch:
    """The market's 26 posts; CareLink has 3 posts on its hiring page asking for FastAPI and
    Terraform; any other company has none (the market's posts are not theirs)."""
    fake = FakeMarketSearch(
        job_post_results(26, DEMAND),
        by_query={"CareLink": hiring_page_results("CareLink", 3, ["FastAPI", "Terraform"])},
    )
    use_market_search(client, fake)
    return fake


def test_each_target_company_s_posts_and_skills_are_listed_apart_and_none_found_says_so(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink", "healthtech")
    add_company(client, roadmap, "Pulsewise", "healthtech")
    search_companies(client)

    snapshot = check_market(client, roadmap)["snapshot"]

    listed = companies(client, roadmap)
    assert found_posts(client, roadmap) == {"CareLink": ("found", 3), "Pulsewise": ("none", 0)}
    post = listed["CareLink"]["posts"][0]
    assert post["title"] == "Backend Engineer 0"
    assert post["url"] == "https://job-boards.greenhouse.io/carelink/jobs/0"
    asked = by_skill(listed["CareLink"]["skills"])
    assert {skill: row["posts"] for skill, row in asked.items()} == {FASTAPI: 3, TERRAFORM: 3}
    assert len(snapshot["posts"]) == 26  # a separate group


def test_target_company_posts_never_change_the_step_order(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    fake = search_companies(client)
    fake.by_query["CareLink"] = hiring_page_results("CareLink", 20, ["Git", "Kubernetes"])
    check_market(client, roadmap)
    order_without = order(client, roadmap)
    add_company(client, roadmap, "CareLink")

    check_market(client, roadmap)

    assert found_posts(client, roadmap) == {"CareLink": ("found", 20)}
    assert order(client, roadmap) == order_without == BY_DEMAND


def test_skills_target_companies_ask_for_are_market_suggestions_marked_with_their_names(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink")
    add_company(client, roadmap, "Pulsewise")
    fake = search_companies(client)
    fake.by_query["Pulsewise"] = hiring_page_results("Pulsewise", 1, ["Terraform", "Kubernetes"])

    market = check_market(client, roadmap)

    asked_by = {s["skill"]["skill_id"]: s["companies"] for s in market["suggestions"]}
    # FastAPI is a target skill: never suggested.
    assert asked_by == {TERRAFORM: ["CareLink", "Pulsewise"], KUBERNETES: ["Pulsewise"]}
    assert order(client, roadmap) == BY_DEMAND  # nothing added by itself


def test_a_domain_shared_by_target_companies_is_suggested_as_the_target_domain_never_set(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink", "healthtech")
    assert market_of(client, roadmap)["shared_domain"] is None  # one company shares nothing
    add_company(client, roadmap, "Nordbank", "fintech")
    add_company(client, roadmap, "Pulsewise", "HealthTech")

    assert market_of(client, roadmap)["shared_domain"] == "healthtech"
    assert target_domain(client, roadmap) is None  # suggested, never set
    set_target_domain(client, roadmap, "healthtech")
    assert market_of(client, roadmap)["shared_domain"] is None


def test_a_new_target_company_asks_for_a_new_snapshot_and_a_removed_one_does_not(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    fake = search_companies(client)
    check_market(client, roadmap)

    assert add_company(client, roadmap, "CareLink").json()["status"] == "pending"

    assert market_of(client, roadmap)["needs_refresh"] is True
    check_market(client, roadmap)
    assert "CareLink Python backend remote" in fake.queries
    assert market_of(client, roadmap)["needs_refresh"] is False
    remove_company(client, roadmap, "CareLink")
    assert market_of(client, roadmap)["needs_refresh"] is False


def test_a_company_removed_and_named_again_is_new_and_asks_for_a_new_snapshot(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink")
    search_companies(client)
    check_market(client, roadmap)
    remove_company(client, roadmap, "CareLink")

    add_company(client, roadmap, "CareLink")

    assert found_posts(client, roadmap) == {"CareLink": ("pending", 0)}
    assert market_of(client, roadmap)["needs_refresh"] is True


def remove_while_it_is_searched(client: TestClient, fake: FakeMarketSearch, name: str) -> None:
    """The company is removed in another tab while its search runs."""
    engine = cast(FastAPI, client.app).state.engine

    async def removed_meanwhile(search: PostSearch) -> object:
        if name in search.query:
            with Session(engine) as other:
                company = other.exec(select(TargetCompany).filter_by(name=name)).one()
                other.delete(company)
                other.commit()
        return await fake(search)

    use_market_search(client, removed_meanwhile)


def test_a_company_removed_during_the_market_check_has_no_posts_and_named_again_is_new(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink")
    remove_while_it_is_searched(client, search_companies(client), "CareLink")
    check_market(client, roadmap)

    add_company(client, roadmap, "CareLink")

    assert found_posts(client, roadmap) == {"CareLink": ("pending", 0)}


@pytest.mark.parametrize("removed", ["Pulsewise", "CareLink"])
def test_a_company_with_a_job_board_keeps_its_posts_only_while_it_is_named(
    client: TestClient, removed: str
) -> None:
    """Pulsewise, named with its job board "pwhealth" (#170): its posts are PWHealth's."""
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink")
    add_company(client, roadmap, "Pulsewise", board="pwhealth")
    fake = search_companies(client)
    fake.by_query["Pulsewise"] = hiring_page_results("PWHealth", 2, ["FastAPI"])
    remove_while_it_is_searched(client, fake, removed)
    check_market(client, roadmap)

    if removed == "Pulsewise":  # named again: not searched yet, none of its old posts
        add_company(client, roadmap, "Pulsewise", board="pwhealth")
        assert found_posts(client, roadmap)["Pulsewise"] == ("pending", 0)
    else:  # still named: its board's posts stand
        assert found_posts(client, roadmap) == {"Pulsewise": ("found", 2)}


def test_long_post_titles_are_cut_to_120_characters_for_market_and_company_posts(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink")
    long_title = "Senior Backend Engineer " + "and more " * 40
    market_post = {**job_post_results(1, DEMAND)[0], "title": long_title}
    company_post = {**hiring_page_results("CareLink", 1, ["Git"])[0], "title": long_title}
    use_market_search(
        client, FakeMarketSearch([market_post], by_query={"CareLink": [company_post]})
    )

    market = check_market(client, roadmap)

    posts = market["snapshot"]["posts"] + market["target_companies"][0]["posts"]
    assert len(posts) == 2
    for post in posts:
        assert 100 < len(post["title"]) <= 120
        assert post["title"].startswith("Senior Backend Engineer and more")
        assert post["title"].endswith("…")


# --- Matching a company's posts when its job-board address differs from its name (#170) ---


def test_a_job_board_slug_that_starts_the_typed_name_finds_the_company_s_posts(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    add_company(client, roadmap, "CareLink Health")  # its board is boards.greenhouse.io/carelink
    search_companies(client)

    check_market(client, roadmap)

    assert found_posts(client, roadmap) == {"CareLink Health": ("found", 3)}


@pytest.mark.parametrize(
    ("named", "owner", "other"),
    [
        (("Care", "CareLink Health"), "CareLink Health", "Care"),  # 8 characters beat 4
        (("CareLink Health", "CareLink"), "CareLink", "CareLink Health"),  # the same key wins
    ],
)
def test_two_named_companies_never_claim_the_same_post_and_the_longest_match_wins(
    client: TestClient, named: tuple[str, str], owner: str, other: str
) -> None:
    roadmap = open_python_backend(client)
    for name in named:
        add_company(client, roadmap, name)
    # Both companies' searches find CareLink's posts at boards.greenhouse.io/carelink.
    use_market_search(
        client,
        FakeMarketSearch(
            job_post_results(26, DEMAND),
            by_query={"Care": hiring_page_results("CareLink", 3, ["FastAPI"])},
        ),
    )

    check_market(client, roadmap)

    assert found_posts(client, roadmap) == {owner: ("found", 3), other: ("none", 0)}


@pytest.mark.parametrize(
    "board",
    ["https://boards.greenhouse.io/pw-health/jobs/12", "jobs.lever.co/pwhealth", "pwhealth"],
)
def test_a_job_board_given_with_a_company_matches_its_posts_instead_of_its_name(
    client: TestClient, board: str
) -> None:
    roadmap = open_python_backend(client)
    added = add_company(client, roadmap, "Pulsewise", board=board)
    fake = search_companies(client)
    fake.by_query = {"Pulsewise": hiring_page_results("PWHealth", 2, ["FastAPI"])}

    check_market(client, roadmap)

    assert added.json()["board"] == "pwhealth"
    assert found_posts(client, roadmap) == {"Pulsewise": ("found", 2)}


@pytest.mark.parametrize(
    "board",
    [
        "https://careers.example.com/pwhealth",  # not an ATS host
        "https://boards.greenhouse.io/",  # no board named
        "https://boards.greenhouse.io/embed/job_board?for=pwhealth",
        "p" * 61,  # longer than a company name
        "https://boards.greenhouse.io/" + "p" * 200,
    ],
)
def test_a_job_board_off_the_ats_hosts_or_too_long_is_refused(
    client: TestClient, board: str
) -> None:
    roadmap = open_python_backend(client)

    refused = add_company(client, roadmap, "Pulsewise", board=board)

    assert list(errors_of(refused)) == ["body.board"]
    assert companies(client, roadmap) == {}


# --- Product needs: a project goal follows what its first version cannot ship without ------
# Ana's clinic booking app at 10 h/week; no chat model at creation, so the goal falls back to
# the Python backend template, whose priority starts with Git.

CLINIC = "A booking app for small clinics, with a FastAPI backend"


def open_clinic_project(client: TestClient, **answers: object) -> str:
    """The Python backend profile of `open_python_backend` with a project goal; returns the
    roadmap's URL."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", 4)
    add_graph_skill(client, SQL, "Intermediate", 2)
    add_graph_skill(client, GIT, "Beginner", 1)
    return open_free_text(client, CLINIC, "project", preferred_format="reading", **answers)


def rank_needs(client: TestClient, *needs: str) -> FakeChatModel:
    """Serve a chat model that ranks `needs` as the project's product needs."""
    model = FakeChatModel(answer=ProductNeedsAnswer(needs=list(needs)))
    use_chat_models(client, model)
    return model


def refresh_needs(client: TestClient, roadmap: str) -> dict[str, Any]:
    response = client.post(f"{roadmap}/product-needs")
    assert response.status_code == 200, response.text
    return response.json()


def test_a_project_goal_follows_its_product_needs_parents_first_and_searches_no_jobs(
    client: TestClient,
) -> None:
    roadmap = open_clinic_project(client)
    market = search_posts(client)
    assert order(client, roadmap) == V1_SKILLS
    rank_needs(client, "FastAPI", "PostgreSQL", "REST API")

    refresh_needs(client, roadmap)

    assert order(client, roadmap) == [FASTAPI, POSTGRESQL, API, REST_API, GIT, DOCKER, AI_CODING]
    why = reasons(client, roadmap)
    assert why[FASTAPI] == "product needs: #1 for your first version"
    assert why[POSTGRESQL] == "product needs: #2 for your first version"
    assert market.searches == []


def test_a_re_plan_reuses_the_stored_product_needs_with_no_new_ai_call(
    client: TestClient,
) -> None:
    roadmap = open_clinic_project(client)
    model = rank_needs(client, "FastAPI", "PostgreSQL", "REST API")
    refresh_needs(client, roadmap)
    calls = len(model.received)

    add_graph_skill(client, DOCKER, "Beginner", 1)

    assert order(client, roadmap) == [FASTAPI, POSTGRESQL, API, REST_API, GIT, AI_CODING]
    assert client.get(f"{roadmap}/product-needs").json()["needs_refresh"] is False
    assert len(model.received) == calls


def describe(client: TestClient, roadmap: str, description: str) -> httpx2.Response:
    return client.put(f"{roadmap}/product-needs/description", json={"description": description})


def test_a_new_project_description_ranks_the_needs_again_and_the_diff_says_why(
    client: TestClient,
) -> None:
    roadmap = open_clinic_project(client)
    rank_needs(client, "FastAPI", "PostgreSQL")
    refresh_needs(client, roadmap)
    model = rank_needs(client, "PostgreSQL", "Docker")

    describe(client, roadmap, "A booking app for clinics that must keep working offline")
    refresh_needs(client, roadmap)

    assert "must keep working offline" in "".join(model.received)
    assert order(client, roadmap)[:2] == [POSTGRESQL, DOCKER]
    why = reasons(client, roadmap)
    assert why[POSTGRESQL] == (
        "project description changed, product needs: moved from #2 to #1 for your first version"
    )
    assert why[FASTAPI] == (
        "project description changed, product needs: not needed for your first version"
    )


@pytest.mark.parametrize("description", ["", "   ", "x" * 301, "A shop\x00"])
def test_an_unusable_project_description_is_refused_and_the_old_one_stays(
    client: TestClient, description: str
) -> None:
    roadmap = open_clinic_project(client)

    assert list(errors_of(describe(client, roadmap, description))) == ["body.description"]
    assert client.get(f"{roadmap}/product-needs").json()["description"] == CLINIC


# --- A new stack: "for a job, or to build something?" picks the priority source (#112) ------

NEW_STACK = "Move to Python backend work with FastAPI"


@pytest.mark.parametrize("purpose", ["job", None], ids=["job", "no-answer"])
def test_a_new_stack_for_a_job_follows_market_demand_with_a_job_search_buffer(
    client: TestClient, today: date, purpose: str | None
) -> None:
    create_developer(client)
    set_runway(client, "6 months")
    roadmap = open_free_text(client, NEW_STACK, "new stack", purpose=purpose)
    market = search_posts(client)

    check_market(client, roadmap)

    buffer = client.get(f"{roadmap}/buffer").json()
    assert (buffer["weeks"], buffer["kind"]) == (8, "job-search")
    assert set(market.queries) == {"Python backend remote"}
    assert client.get(f"{roadmap}/product-needs").status_code == 404


def test_a_new_stack_to_build_something_follows_product_needs_with_a_launch_buffer(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    set_runway(client, "6 months")
    roadmap = open_free_text(client, NEW_STACK, "new stack", purpose="build")
    market = search_posts(client)
    rank_needs(client, "Docker")

    refresh_needs(client, roadmap)

    buffer = client.get(f"{roadmap}/buffer").json()
    assert (buffer["weeks"], buffer["kind"]) == (4, "launch")
    assert order(client, roadmap)[0] == DOCKER
    assert client.get(f"{roadmap}/market").status_code == 404
    assert market.searches == []


@pytest.mark.parametrize("goal_type", ["role", "project"])
def test_only_a_new_stack_keeps_an_answer_to_job_or_build(
    client: TestClient, goal_type: str
) -> None:
    create_developer(client)

    roadmap = open_free_text(client, NEW_STACK, goal_type, purpose="build")

    assert client.get(roadmap).json()["purpose"] is None
