"""Capability 3 — learning path, through the HTTP seam (TestClient + temporary SQLite)."""

import re
from datetime import date, timedelta
from typing import cast

import httpx2
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import ORMExecuteState
from sqlmodel import Session, col, select

from app.domain.enrichment import TextSource
from app.domain.follow_ups import FollowUpQuestions, QuestionKind, SuggestedQuestion
from app.domain.market import PostSearch
from app.domain.path import StepStatus
from app.domain.product_needs import ProductNeedsAnswer
from app.domain.profile import GoalType, Level
from app.goals import GOAL_TEXT_ERROR
from app.models import PathVersion, Roadmap, RoadmapTarget, Step, TargetCompany
from app.roadmaps import Roadmaps
from app.web import get_today
from tests.acceptance.test_cap_gap import rows
from tests.acceptance.test_cap_profile import (
    add_custom_skill,
    add_graph_skill,
    confirm_detected,
    create_developer,
    profile_skill_id,
)
from tests.conftest import (
    TODAY,
    CsrfTestClient,
    FakeChatModel,
    FakeMarketSearch,
    busy_text,
    hiring_page_results,
    job_post_results,
    opening_tags,
    timeout_error,
    use_chat_models,
    use_market_search,
)

HTMX = {"HX-Request": "true"}


FIXED_FIELDS = ("hours_per_week", "target_date", "target_domain", "preferred_format")


def test_the_goal_step_asks_only_for_the_goal(client: TestClient) -> None:
    create_developer(client)

    page = client.get("/profile").text

    for field in FIXED_FIELDS:
        assert f'name="{field}"' not in page
    assert "Next: a few questions about your time and format." in page
    assert "three questions" not in page


def test_the_questions_page_asks_hours_date_domain_and_format_once(client: TestClient) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend"}, headers=HTMX
    ).text

    for field in FIXED_FIELDS:
        assert page.count(f'name="{field}"') == 1, field
    assert 'name="hours_per_week" type="number" min="1" max="60" value="5"' in page
    assert 'name="target_date" type="date"' in page
    for value in ("video", "reading", "hands-on"):
        assert f'<option value="{value}"' in page


HOURS_ERROR = "Hours per week must be a whole number from 1 to 60."
DATE_ERROR = "The target date must be a date in the future."
FORMAT_ERROR = "Choose a preferred format: video, reading or hands-on."


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("hours_per_week", "0", HOURS_ERROR),
        ("hours_per_week", "61", HOURS_ERROR),
        ("hours_per_week", "2.5", HOURS_ERROR),
        ("hours_per_week", "five", HOURS_ERROR),
        ("target_date", date.today().isoformat(), DATE_ERROR),
        ("target_date", (date.today() - timedelta(days=3)).isoformat(), DATE_ERROR),
        ("target_date", "next spring", DATE_ERROR),
        ("preferred_format", "podcast", FORMAT_ERROR),
    ],
)
def test_invalid_answers_re_render_the_questions_form_with_errors_and_store_nothing(
    client: TestClient, field: str, value: str, message: str
) -> None:
    create_developer(client)
    answers = {"hours_per_week": "8", "target_date": "", "preferred_format": "video"}

    response = client.post(
        "/roadmaps",
        data={"template_id": "python-backend", **answers, field: value},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert 'id="goal-panel"' in response.text and "Build my roadmap" in response.text
    assert message in response.text
    assert f'value="{value}"' in response.text or field == "preferred_format"
    assert 'name="template_id"' in client.get("/profile").text  # no roadmap was made


def test_a_refused_template_goal_without_htmx_renders_a_full_page_with_the_error_and_form(
    client: TestClient,
) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps", data={"template_id": "python-backend", "hours_per_week": "0"}
    )

    assert response.status_code == 422
    assert "<html" in response.text
    assert HOURS_ERROR in response.text
    assert 'name="template_id" value="python-backend"' in response.text


def test_a_refused_answer_to_the_questions_step_without_htmx_renders_a_full_page(
    client: TestClient,
) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend", "hours_per_week": "0"}
    )

    assert response.status_code == 422
    assert "<html" in response.text
    assert HOURS_ERROR in response.text
    assert 'name="template_id" value="python-backend"' in response.text


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"goal_text": "", "goal_type": "role"}, GOAL_TEXT_ERROR),
        ({"goal_text": "Rust dev", "goal_type": "role", "hours_per_week": "0"}, HOURS_ERROR),
    ],
)
def test_a_refused_free_text_goal_shows_the_error_and_form_as_the_request_can_show_it(
    client: TestClient, headers: dict[str, str], form: dict[str, str], message: str
) -> None:
    create_developer(client)

    response = client.post("/roadmaps/free-text", data=form, headers=headers)

    assert response.status_code == 422
    assert message in response.text
    assert 'name="goal_text"' in response.text
    assert ("<html" in response.text) is (not headers)  # a full page only without HTMX


def test_a_refused_answer_keeps_the_goal_and_the_follow_up_answers_on_the_questions_form(
    client: TestClient,
) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": "Rust dev",
            "goal_type": "new stack",
            "purpose": "build",
            "hours_per_week": "0",
            "follow_up_question": "Which kind of service?",
            "follow_up_answer": "Internal worker",
        },
        headers=HTMX,
    )

    assert response.status_code == 422
    assert HOURS_ERROR in response.text and "Build my roadmap" in response.text
    assert '<input type="hidden" name="goal_text" value="Rust dev">' in response.text
    assert 'data-follow-up="Which kind of service?"' in response.text
    assert 'value="Internal worker"' in response.text
    assert 'value="build" checked' in response.text


NO_JS_GOAL = {"goal_text": "Build APIs with FastAPI", "goal_type": "project"}
NO_JS_QUESTION = "Which kind of service?"
NO_JS_QUESTIONS = FollowUpQuestions(
    questions=[
        SuggestedQuestion(
            text=NO_JS_QUESTION,
            kind=QuestionKind.SINGLE_CHOICE,
            options=["Public REST API", "Internal worker"],
        )
    ]
)
AI_DOWN = "AI is unavailable right now"


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
@pytest.mark.parametrize(
    "goal", [NO_JS_GOAL, {"template_id": "python-backend"}], ids=["free-text", "template"]
)
def test_the_questions_step_is_a_full_page_without_htmx_and_a_fragment_with_it(
    client: TestClient, headers: dict[str, str], goal: dict[str, str]
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(answers=[NO_JS_QUESTIONS]))

    response = client.post(
        "/roadmaps/questions", data={**goal, "hours_per_week": "9"}, headers=headers
    )

    assert response.status_code == 200
    page = response.text
    assert NO_JS_QUESTION in page
    assert 'value="9"' in page  # the answers so far are kept
    assert (goal.get("goal_text") or "Python backend") in page
    assert ("<html" in page) is (not headers)
    if goal.get("goal_text"):
        assert 'name="goal_text" value="Build APIs with FastAPI"' in page
    if not headers:
        assert '<meta name="csrf-token"' in page
        assert "<header" in page
        assert 'name="csrf_token"' in page  # the form's own token, for a post without JS


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
def test_the_questions_step_without_the_ai_shows_the_notice_as_the_request_can_show_it(
    client: TestClient, headers: dict[str, str]
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(error=timeout_error()))

    response = client.post("/roadmaps/questions", data=NO_JS_GOAL, headers=headers)

    assert response.status_code == 200
    assert AI_DOWN in response.text
    assert NO_JS_QUESTION not in response.text
    assert ("<html" in response.text) is (not headers)
    assert ('hx-swap-oob="true"' in response.text) is bool(headers)


@pytest.mark.parametrize(
    "goal", [NO_JS_GOAL, {"template_id": "python-backend"}], ids=["free-text", "template"]
)
def test_without_js_the_full_page_follow_up_form_completes_the_goal_and_lands_on_the_roadmap(
    client: TestClient, goal: dict[str, str]
) -> None:
    create_developer(client)
    use_chat_models(client, FakeChatModel(answers=[NO_JS_QUESTIONS]))
    page = client.post("/roadmaps/questions", data=goal).text
    assert "<html" in page

    # The browser submits the form's own fields and follows the redirect.
    main = page[page.index("<main") :]  # past the header's Switch developer form
    form = re.search(r"<form[^>]*>(.*?)</form>", main, re.S)
    assert form is not None
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form[1]))
    action = re.search(r'<form method="post" action="([^"]+)"', main)
    assert action is not None
    response = client.post(
        action[1],
        data={**fields, "hours_per_week": "6", "preferred_format": "video", "target_date": ""},
        follow_redirects=False,
    )

    assert response.status_code == 303, response.text
    landed = client.get(response.headers["location"])
    assert re.fullmatch(r"/roadmaps/\d+", response.headers["location"])
    assert landed.status_code == 200
    assert "<html" in landed.text
    assert (goal.get("goal_text") or "Python backend") in landed.text


@pytest.fixture
def clashing_roadmap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The next roadmap to open clashes with a store constraint that no earlier roadmap of
    the template explains."""

    def clash(request: Request, session: Session, roadmap: Roadmap) -> Response:
        raise IntegrityError("insert", {}, Exception("clash"))

    monkeypatch.setattr("app.api.roadmaps.open_roadmap", clash)


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
def test_a_clashing_template_goal_shows_the_roadmaps_changed_message_with_the_form(
    client: TestClient, clashing_roadmap: None, headers: dict[str, str]
) -> None:
    create_developer(client)

    response = client.post("/roadmaps", data={"template_id": "python-backend"}, headers=headers)

    assert response.status_code == 409
    assert "Your roadmaps changed meanwhile" in response.text
    assert 'name="template_id" value="python-backend"' in response.text
    assert ("<html" in response.text) is (not headers)


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["no-htmx", "htmx"])
def test_a_clashing_free_text_goal_shows_the_roadmaps_changed_message_with_the_form(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    create_developer(client)

    def clash(*args: object) -> None:
        raise IntegrityError("insert", {}, Exception("clash"))

    monkeypatch.setattr(Roadmaps, "activate", clash)

    response = client.post(
        "/roadmaps/free-text", data={"goal_text": "Build a python api"}, headers=headers
    )

    assert response.status_code == 409
    assert "Your roadmaps changed meanwhile" in response.text
    assert "Build a python api" in response.text
    assert ("<html" in response.text) is (not headers)


GIT, PYTHON, SQL, API, REST_API, FASTAPI, POSTGRESQL, DOCKER = 233, 75, 92, 221, 377, 430, 14, 13
AI_CODING = "AI-assisted coding"  # the baseline skill: last step, a custom skill
JAVASCRIPT, NODE, NEXT_JS = 7, 33, 113


def open_python_backend(client: TestClient, target_date: str = "") -> str:
    """A seeded profile (Python above target, SQL at it, Git below it) choosing the
    Python backend template at 10 hours a week; returns the roadmap page's path."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", "4")
    add_graph_skill(client, SQL, "Intermediate", "2")
    add_graph_skill(client, GIT, "Beginner", "1")
    add_custom_skill(client, "Rust", "Expert", "3")  # not a target: no step
    response = client.post(
        "/roadmaps",
        data={
            "template_id": "python-backend",
            "hours_per_week": "10",
            "target_date": target_date,
            "preferred_format": "reading",
        },
    )
    assert response.status_code == 200
    return response.url.path


def test_the_roadmap_page_shows_the_ordered_steps_and_highlights_the_next_one(
    client: TestClient, today: date
) -> None:
    page = client.get(open_python_backend(client)).text

    steps = rows(page, "data-step")
    # Priority 1 Git; priority 2 API before REST API (parent first); priority 3 by name.
    assert list(steps) == [GIT, API, REST_API, FASTAPI, POSTGRESQL, DOCKER, AI_CODING]
    assert [step["position"] for step in steps.values()] == ["1", "2", "3", "4", "5", "6", "7"]
    assert steps[GIT] == {
        "position": "1",
        "current": "Beginner",
        "target": "Intermediate",
        "hours": "20",
        "weeks": "2",
        "status": "pending",
        "next": "true",
    }
    assert [step["next"] for step in steps.values()].count("true") == 1
    assert steps[REST_API]["hours"] == "30"  # missing → Intermediate: 10 + 20
    assert steps[DOCKER]["weeks"] == "1"
    assert "Build and explain Git features at Intermediate level" in page
    assert "Build a small project that uses REST API to implement one feature end to end" in page
    assert "Needed before REST API" in page  # why now, for API
    assert "Highest priority for your goal" in page  # why now, for Git
    assert 'href="https://fastapi.tiangolo.com/tutorial/"' in page
    assert "Next step" in page


@pytest.mark.parametrize(
    ("target_date", "on_track", "message"),
    [
        ("2027-03-01", "no", "Behind your target date"),
        ("2027-03-15", "yes", "On track for your target date"),
        ("", "unknown", "No target date"),
    ],
)
def test_the_roadmap_shows_its_expected_finish_date_and_whether_it_is_on_track(
    client: TestClient, today: date, target_date: str, on_track: str, message: str
) -> None:
    page = client.get(open_python_backend(client, target_date)).text

    # 140 hours at 10 hours a week: 14 weeks from today.
    (finish,) = rows_without_skill(page, "data-finish")
    assert finish == {"finish": "2027-03-15", "weeks": "14", "on-track": on_track}
    assert "15 Mar 2027" in page
    assert message in page


def test_path_version_1_and_its_steps_are_stored(client: TestClient, today: date) -> None:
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

    assert [step.skill_id for step in steps] == [
        GIT,
        API,
        REST_API,
        FASTAPI,
        POSTGRESQL,
        DOCKER,
        None,
    ]  # None: the baseline
    assert {step.status for step in steps} == {StepStatus.PENDING}
    git = steps[0]
    assert (git.position, git.current_level, git.target_level) == (1, "Beginner", "Intermediate")
    assert git.objective.startswith("Build and explain Git features at Intermediate level")
    assert git.checkpoint.startswith("Build a small project that uses Git")
    assert git.why_now == "Highest priority for your goal"
    assert git.resources == [
        {"title": "Git official documentation", "url": "https://git-scm.com/doc"}
    ]
    assert (git.estimate_hours, git.estimate_weeks) == (20, 2)


def rows_without_skill(page: str, marker: str) -> list[dict[str, str]]:
    """The data attributes of every element carrying `marker`."""
    return [
        dict(re.findall(r'data-([a-z-]+)="([^"]*)"', opening))
        for opening in re.findall(r"<[a-z]+ [^>]*>", page)
        if marker in opening
    ]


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
V1_ROWS = [
    GIT,
    API,
    REST_API,
    FASTAPI,
    POSTGRESQL,
    DOCKER,
    AI_CODING,
]  # the same steps, as the page keys them


def diff(page: str) -> dict[int | str, tuple[str, str]]:
    """The "What changed" panel: each step's skill → (kept / added / dropped, reason)."""
    return {
        skill: (row["change"], row["reason"]) for skill, row in rows(page, "data-change").items()
    }


def path_version(page: str) -> str:
    (version,) = rows_without_skill(page, "data-path-version")
    return version["path-version"]


STILL_NEEDED = ("kept", "still needed for your goal")


def test_excluding_a_skill_re_plans_into_one_new_version_with_its_diff(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]
    assert path_version(page) == "2"
    assert diff(page) == {
        **dict.fromkeys([*V1_ROWS[:5], AI_CODING], STILL_NEEDED),
        DOCKER: ("dropped", "excluded by you"),
    }


def test_adding_a_skill_re_plans_with_the_skill_added_by_you(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = client.post(
        f"{roadmap}/additions", data={"name": "Elixir", "level": "Beginner"}, headers=HTMX
    ).text

    assert stored_versions(client, roadmap) == [V1, [*V1, None]]
    assert diff(page)["Elixir"] == ("added", "added by you")
    steps = rows(page, "data-step")
    assert steps["Elixir"]["next"] == "false"
    (finish,) = rows_without_skill(page, "data-finish")
    assert finish["weeks"] == "15"  # 140 + 10 hours at 10 a week


REDIS, SUGGESTION = 19, "data-market-suggestion"


def test_adding_a_market_suggestion_re_plans_and_the_diff_says_it_was_added_by_you(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    search_posts(client, mentions={**DEMAND, "Redis": 16})
    refresh_market(client, roadmap)
    assert [row["name"] for row in rows_without_skill(client.get(roadmap).text, SUGGESTION)] == [
        "Redis"
    ]
    before = stored_versions(client, roadmap)

    page = client.post(
        f"{roadmap}/additions", data={"name": "Redis", "level": "Beginner"}, headers=HTMX
    ).text

    assert len(stored_versions(client, roadmap)) == len(before) + 1
    assert diff(page)[REDIS] == ("added", "added by you")
    assert rows_without_skill(page, SUGGESTION) == []


def test_undoing_an_adjustment_re_plans_into_one_new_version(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    (undo,) = re.findall(r'data-undo="([^"]+)"', page)

    page = client.post(undo, headers=HTMX).text

    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1]
    assert path_version(page) == "3"
    assert diff(page)[DOCKER] == ("added", "needed for your goal")


def test_each_profile_change_re_plans_the_active_roadmap_into_one_new_version(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = add_graph_skill(client, DOCKER, "Beginner", "1").text  # Docker at its target
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]
    docker_row = profile_skill_id(page, f'data-skill-id="{DOCKER}"')

    client.put(f"/profile/skills/{docker_row}", data={"level": "Expert", "years": "2"})
    assert len(stored_versions(client, roadmap)) == 2  # still at target: no new version

    client.delete(f"/profile/skills/{docker_row}", headers=HTMX)  # Docker below target again
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1]

    add_custom_skill(client, "Elixir", "Expert", "3")  # not in the goal: no new version
    assert len(stored_versions(client, roadmap)) == 3

    confirm_detected(client, "Beginner", "1", skill_id=str(DOCKER))  # from a GitHub import
    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER, V1, WITHOUT_DOCKER]

    page = client.get(roadmap).text
    assert path_version(page) == "4"
    assert diff(page)[DOCKER] == ("dropped", "already at target level in your profile")


def test_confirming_several_detected_skills_at_once_makes_one_version_with_every_reason(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    response = client.post(
        "/profile/github-import/confirm-selected",
        data={
            "key": [f"id:{DOCKER}", f"id:{GIT}", "custom:Elixir", "custom:Rust"],
            "level": ["Beginner", "Intermediate", "Advanced", "Beginner"],
            "years": ["1", "2", "3", "0"],
            "selected": [f"id:{DOCKER}", f"id:{GIT}", "custom:Elixir"],  # Rust left out
        },
        headers=HTMX,
    )

    assert response.status_code == 200
    assert stored_versions(client, roadmap) == [
        V1,
        [GIT, API, REST_API, FASTAPI, POSTGRESQL, None],
    ]
    page = client.get(roadmap).text
    assert path_version(page) == "2"
    changes = diff(page)
    assert changes[DOCKER] == ("dropped", "already at target level in your profile")
    assert changes[GIT] == STILL_NEEDED  # already in the profile: skipped, kept at Beginner
    assert changes[FASTAPI] == STILL_NEEDED


def confirm_selected(client: TestClient, **fields: list[str]):
    return client.post("/profile/github-import/confirm-selected", data=fields, headers=HTMX)


def profile_skill_names(client: TestClient) -> list[str]:
    page = client.get("/profile").text
    return re.findall(r'<td class="py-2 pr-4 font-medium text-slate-900">([^<]+?)\s*(?:<|$)', page)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (  # the second selected row has an empty Years field
            {
                "key": [f"id:{DOCKER}", f"id:{GIT}"],
                "level": ["Beginner", "Intermediate"],
                "years": ["1", ""],
                "selected": [f"id:{DOCKER}", f"id:{GIT}"],
            },
            "Git",
        ),
        (  # a custom name that is a graph skill
            {
                "key": [f"id:{DOCKER}", "custom:Python"],
                "level": ["Beginner", "Beginner"],
                "years": ["1", "1"],
                "selected": [f"id:{DOCKER}", "custom:Python"],
            },
            "Python",
        ),
        (  # an unknown graph id
            {
                "key": [f"id:{DOCKER}", "id:999999"],
                "level": ["Beginner", "Beginner"],
                "years": ["1", "1"],
                "selected": [f"id:{DOCKER}", "id:999999"],
            },
            "999999",
        ),
        (  # nothing selected
            {"key": [f"id:{DOCKER}"], "level": ["Beginner"], "years": ["1"]},
            "Select at least one skill",
        ),
        (  # the parallel lists differ in length
            {
                "key": [f"id:{DOCKER}", f"id:{GIT}"],
                "level": ["Beginner"],
                "years": ["1", "2"],
                "selected": [f"id:{DOCKER}"],
            },
            "",
        ),
    ],
)
def test_a_refused_bulk_confirm_writes_nothing_and_makes_no_version(
    client: TestClient, today: date, fields: dict[str, list[str]], message: str
) -> None:
    roadmap = open_python_backend(client)
    before = profile_skill_names(client)

    response = confirm_selected(client, **fields)

    assert response.status_code == 422
    assert message in response.text
    assert response.headers["HX-Reswap"] == "none"
    assert profile_skill_names(client) == before
    assert stored_versions(client, roadmap) == [V1]


def test_a_skill_at_target_level_in_the_profile_is_dropped_with_that_reason(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    add_graph_skill(client, DOCKER, "Beginner", "1")

    page = client.get(roadmap).text

    assert diff(page)[DOCKER] == ("dropped", "already at target level in your profile")


def test_a_graph_skill_added_to_the_gap_brings_new_implied_skills_with_their_reason(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = client.post(
        f"{roadmap}/additions", data={"name": "Next.js", "level": "Beginner"}, headers=HTMX
    ).text

    changes = diff(page)
    assert changes[NEXT_JS] == ("added", "added by you")
    assert changes[NODE] == ("added", "new implied skill for Next.js")
    assert changes[JAVASCRIPT] == ("added", "new implied skill for Node.js")


def test_earlier_versions_stay_viewable_read_only_with_their_steps_and_statuses(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    history = re.findall(r'href="([^"]+)" data-version-link="(\d+)"', page)
    assert history == [(f"{roadmap}/versions/2", "2"), (f"{roadmap}/versions/1", "1")]

    response = client.get(f"{roadmap}/versions/1")

    assert response.status_code == 200
    assert path_version(response.text) == "1"
    steps = rows(response.text, "data-step")
    assert list(steps) == V1_ROWS
    assert {step["status"] for step in steps.values()} == {"pending"}
    assert "data-completes" not in response.text  # read-only
    assert "Read-only" in response.text
    assert len(stored_versions(client, roadmap)) == 2  # viewing re-plans nothing


def test_the_history_lists_five_versions_and_folds_older_ones_behind_show_all(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    page = ""
    for _ in range(3):  # exclude, undo: versions 2 to 7
        page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
        (undo,) = re.findall(r'data-undo="([^"]+)"', page)
        page = client.post(undo, headers=HTMX).text
    assert len(stored_versions(client, roadmap)) == 7

    history = page[page.index('id="version-history"') :]  # last on the page (#192)
    shown = re.findall(r'data-version-link="(\d+)"', history.split("<details", 1)[0])
    folded = re.findall(r'data-version-link="(\d+)"', history.split("<details", 1)[1])

    assert shown == ["7", "6", "5", "4", "3"]
    assert folded == ["2", "1"]
    assert "Show all versions" in page
    assert client.get(f"{roadmap}/versions/1").status_code == 200  # a folded one stays reachable


def test_a_short_history_has_no_show_all_control(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    assert "data-version-link" in page
    assert "Show all versions" not in page


def test_an_unknown_version_or_another_developers_version_is_not_found(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    assert client.get(f"{roadmap}/versions/2").status_code == 404
    create_developer(client, "Bo Example", "bo@example.com")

    assert client.get(f"{roadmap}/versions/1").status_code == 404


def version_nav(page: str) -> dict[str, str]:
    """The version page's own navigation links, by kind (previous, next, profile, current)."""
    return {
        kind: href for href, kind in re.findall(r'href="([^"]+)" data-version-nav="(\w+)"', page)
    }


def test_a_version_links_to_the_versions_either_side_only_when_they_exist(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    (undo,) = re.findall(r'data-undo="([^"]+)"', page)
    client.post(undo, headers=HTMX)  # versions 1 to 3

    first = version_nav(client.get(f"{roadmap}/versions/1").text)
    middle = version_nav(client.get(f"{roadmap}/versions/2").text)
    last = version_nav(client.get(f"{roadmap}/versions/3").text)

    assert "previous" not in first and first["next"] == f"{roadmap}/versions/2"
    assert middle["previous"] == f"{roadmap}/versions/1"
    assert middle["next"] == f"{roadmap}/versions/3"
    assert last["previous"] == f"{roadmap}/versions/2" and "next" not in last


def test_a_version_links_back_to_the_skill_profile_and_the_current_path(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    links = version_nav(client.get(f"{roadmap}/versions/1").text)

    assert links["profile"] == "/profile"
    assert links["current"] == roadmap


def test_viewing_the_roadmap_again_makes_no_new_version(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)

    client.get(roadmap)
    page = client.get(roadmap).text

    assert stored_versions(client, roadmap) == [V1]
    assert path_version(page) == "1"
    assert "What changed" not in page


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


def test_a_roadmap_from_before_the_baseline_shows_fixed_tips_and_re_plans_to_add_it(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    store_pre_baseline_path(client, roadmap)

    response = client.get(roadmap)

    assert response.status_code == 200
    page = response.text
    assert stored_versions(client, roadmap) == [V1[:-1], V1]
    assert path_version(page) == "2"
    assert diff(page) == {
        **dict.fromkeys(V1_ROWS[:-1], STILL_NEEDED),
        AI_CODING: ("added", "needed for your goal"),
    }
    assert list(rows(page, "data-step")) == V1_ROWS
    assert re.findall(r'data-ai-tip="(\w+)"', page) == ["fixed"] * len(V1_ROWS)
    assert "Write your own attempt first" in page  # the fixed tip for Intermediate
    assert "Older AI checkpoint 1." in page  # the AI's text is kept as it was


def test_choosing_a_goal_from_htmx_redirects_to_the_roadmap(client: TestClient) -> None:
    create_developer(client)

    response = client.post("/roadmaps", data={"template_id": "ai-engineer"}, headers=HTMX)

    assert response.status_code == 200
    roadmap = response.headers["HX-Redirect"]
    assert rows(client.get(roadmap).text, "data-step")  # a path from the defaults


# Multiple roadmaps: one per goal, exactly one active, the profile shared.


def active_roadmap(page: str) -> str:
    """The link to the active roadmap in the profile's goal panel."""
    (link,) = re.findall(r'href="([^"]+)"[^>]*data-active-roadmap', page)
    return link


def roadmap_list(page: str) -> dict[str, dict[str, str]]:
    """The "My roadmaps" list: each roadmap's link → its data attributes."""
    return {row.pop("roadmap"): row for row in rows_without_skill(page, "data-roadmap=")}


def test_a_new_goal_opens_a_second_active_roadmap_and_keeps_the_first_intact(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    client.post(f"{first}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)
    page = client.get(first).text
    url = re.search(r'hx-post="([^"]+)" data-completes="1"', page)
    assert url
    client.post(url.group(1), headers=HTMX)  # Git done: version 3
    before = client.get(first).text

    response = client.post("/roadmaps", data={"template_id": "ai-engineer"})

    assert response.status_code == 200
    second = response.url.path
    assert second != first
    assert "AI engineer" in response.text
    assert active_roadmap(client.get("/profile").text) == second
    assert stored_versions(client, first) == [V1, WITHOUT_DOCKER, WITHOUT_DOCKER]
    after = client.get(first).text
    assert stored_versions(client, first) == [V1, WITHOUT_DOCKER, WITHOUT_DOCKER]  # no re-plan
    assert rows(after, "data-step") == rows(before, "data-step")  # statuses kept
    assert rows(after, "data-adjustment") == rows(before, "data-adjustment")
    assert DOCKER in rows(after, "data-excluded-item")


def test_choosing_the_goal_template_of_an_earlier_roadmap_reopens_it(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    second = client.post("/roadmaps", data={"template_id": "ai-engineer"}).url.path

    response = client.post("/roadmaps", data={"template_id": "python-backend"})

    assert response.url.path == first
    assert active_roadmap(client.get("/profile").text) == first
    assert stored_versions(client, first) == [V1]  # the same roadmap, nothing re-made
    page = client.get(first).text
    assert "data-follow-up-answer" not in page  # its own answers, not the new ones
    assert client.get(second).status_code == 200


def test_asking_the_questions_for_an_earlier_roadmap_s_template_reopens_it_at_once(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    client.post("/roadmaps", data={"template_id": "ai-engineer"})

    response = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend"}, headers=HTMX
    )

    assert response.headers["HX-Redirect"] == first
    assert active_roadmap(client.get("/profile").text) == first


def test_a_template_roadmap_made_by_a_concurrent_request_is_reopened_not_duplicated(
    client: TestClient, today: date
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
            made.append(f"/roadmaps/{roadmap.id}")

    event.listen(Session, "do_orm_execute", other_request)
    try:
        response = client.post("/roadmaps", data={"template_id": "ai-engineer"})
    finally:
        event.remove(Session, "do_orm_execute", other_request)

    assert response.status_code == 200
    assert response.url.path == made[0]
    assert active_roadmap(client.get("/profile").text) == made[0]


def test_my_roadmaps_lists_each_goal_with_its_progress_last_update_and_the_active_one(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    page = client.get(first).text
    url = re.search(r'hx-post="([^"]+)" data-completes="1"', page)
    assert url
    client.post(url.group(1), headers=HTMX)  # Git done
    second = client.post("/roadmaps", data={"template_id": "ai-engineer"}).url.path

    listed = roadmap_list(client.get("/profile").text)
    assert list(listed) == [second, first]  # the latest update first
    assert {k: listed[first][k] for k in ("goal", "done", "total", "active")} == {
        "goal": "Python backend",
        "done": "1",
        "total": "7",
        "active": "false",
    }
    assert listed[second]["goal"] == "AI engineer"
    assert listed[second]["active"] == "true"
    assert listed[second]["done"] == "0"
    assert date.fromisoformat(listed[first]["updated"][:10]) <= date.today()
    assert "data-roadmap=" not in client.get(second).text  # not on the roadmap page (#192)


def test_switching_back_shows_the_earlier_roadmap_as_it_was_left(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    before = client.get(first).text
    second = client.post("/roadmaps", data={"template_id": "ai-engineer"}).url.path

    response = client.post(f"{first}/activation")

    assert response.status_code == 200
    assert response.url.path == first
    assert active_roadmap(client.get("/profile").text) == first
    assert roadmap_list(client.get("/profile").text)[second]["active"] == "false"
    assert rows(response.text, "data-step") == rows(before, "data-step")
    assert stored_versions(client, first) == [V1]
    assert "What changed" not in response.text


def test_switching_back_re_plans_the_earlier_roadmap_against_the_profile_changed_since(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)
    client.post("/roadmaps", data={"template_id": "ai-engineer"})
    add_graph_skill(client, DOCKER, "Beginner", "1")  # re-plans only the active roadmap

    assert stored_versions(client, first) == [V1]
    page = client.post(f"{first}/activation").text

    assert stored_versions(client, first) == [V1, WITHOUT_DOCKER]
    assert diff(page)[DOCKER] == ("dropped", "already at target level in your profile")


def test_another_developers_roadmap_is_never_listed_or_switchable(
    client: TestClient, today: date
) -> None:
    adas = open_python_backend(client)
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")
    bos = client.post("/roadmaps", data={"template_id": "ai-engineer"}).url.path

    assert client.post(f"{adas}/activation").status_code == 404
    assert list(roadmap_list(client.get("/profile").text)) == [bos]
    assert active_roadmap(client.get("/profile").text) == bos


def test_new_goal_on_the_roadmap_page_offers_the_goal_templates_and_a_free_text_goal(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    assert 'href="/roadmaps/new"' in client.get(roadmap).text
    assert 'href="/roadmaps/new"' in client.get("/profile").text

    page = client.get("/roadmaps/new").text

    assert 'action="/roadmaps/questions"' in page
    assert 'name="template_id" value="ai-engineer"' in page
    assert 'name="goal_text"' in page


def test_new_goal_page_says_only_a_ready_made_goal_reopens_its_roadmap(
    client: TestClient, today: date
) -> None:
    open_python_backend(client)

    page = client.get("/roadmaps/new").text

    assert "A ready-made goal you already have reopens its roadmap." in page
    assert "A goal you already have reopens its roadmap." not in page


def test_a_refused_answer_for_a_new_goal_shows_the_goal_form_again(
    client: TestClient, today: date
) -> None:
    open_python_backend(client)

    response = client.post(
        "/roadmaps/questions",
        data={"template_id": "ai-engineer", "hours_per_week": "0"},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert HOURS_ERROR in response.text
    assert 'name="template_id" value="ai-engineer"' in response.text


def header(page: str) -> dict[str, str]:
    """The header's "My roadmap" nav item: its link and the goal it names."""
    (found,) = re.findall(
        r'<a href="([^"]+)" data-nav="roadmap".*?data-nav-goal title="([^"]*)"', page, re.DOTALL
    )
    return {"roadmap": found[0], "goal": found[1]}


def header_html(page: str) -> str:
    """The page's site header, home link included."""
    match = re.search(r"<header.*?</header>", page, re.DOTALL)
    assert match, "no header on the page"
    return match[0]


def test_the_header_names_the_active_goal_once_and_has_no_next_step(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)

    for url in ("/profile", first, f"{first}/versions/1", "/roadmaps/new", "/skill-map"):
        page = header_html(client.get(url).text)
        assert header(page) == {"roadmap": first, "goal": "Python backend"}, url
        links = re.findall(r'href="([^"]+)"', page)
        assert [link for link in links if link.startswith("/roadmaps/")] == [first], url
        text = " ".join(re.sub(r"<[^>]+>", " ", page).split())
        assert text.count("Python backend") == 1, url
        assert "Next step" not in text and "Roadmap complete" not in text, url
    summary = client.get(first).text
    assert 'href="#next-step" data-summary-next="Git"' in summary  # the roadmap's summary

    second = client.post("/roadmaps", data={"template_id": "ai-engineer"}).url.path
    inactive = header_html(client.get(first).text)
    assert header(inactive) == {"roadmap": second, "goal": "AI engineer"}  # first is inactive
    assert 'aria-current="page"' not in inactive


def test_completing_a_step_refreshes_the_header_and_the_summary_s_next_step_in_place(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    url = re.search(r'hx-post="([^"]+)" data-completes="1"', page)
    assert url

    response = client.post(url.group(1), headers=HTMX)

    assert 'hx-swap-oob="true"' in response.text
    assert header(response.text) == {"roadmap": roadmap, "goal": "Python backend"}
    assert 'data-summary-next="API"' in response.text


def test_a_profile_change_refreshes_the_header_in_place(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)

    response = add_graph_skill(client, GIT, "Intermediate", "2")  # Git leaves the path

    assert 'id="site-header" hx-swap-oob="true"' in response.text
    assert header(response.text) == {"roadmap": roadmap, "goal": "Python backend"}


def test_a_free_text_goal_opens_another_active_roadmap_next_to_the_first(
    client: TestClient, today: date
) -> None:
    first = open_python_backend(client)

    response = client.post(
        "/roadmaps/free-text",
        data={"goal_text": "Build mobile apps with Flutter", "goal_type": "role"},
        headers=HTMX,
    )

    assert response.status_code == 200
    second = response.headers["HX-Redirect"]
    assert second != first
    assert active_roadmap(client.get("/profile").text) == second
    assert stored_versions(client, first) == [V1]


def test_confirming_a_detected_skill_refreshes_the_header_in_place(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    response = confirm_detected(client, "Intermediate", "2", skill_id=str(GIT))

    assert 'id="site-header" hx-swap-oob="true"' in response.text
    assert header(response.text) == {"roadmap": roadmap, "goal": "Python backend"}


def test_a_path_is_shown_at_once_with_template_text_and_asks_once_for_its_enrichment(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = client.get(roadmap).text

    assert list(rows(page, "data-step")) == V1_ROWS
    assert re.findall(r'hx-post="([^"]+/enrichment)" hx-trigger="load"', page) == [
        f"{roadmap}/versions/1/enrichment"
    ]
    assert set(re.findall(r'data-text-by="(\w+)"', page)) == {"pending"}
    assert set(re.findall(r'data-resources-by="(\w+)"', page)) == {"pending"}
    assert "Build and explain Git features at Intermediate level" in page
    assert 'href="https://git-scm.com/doc"' in page


def test_a_re_plan_stores_its_version_at_once_and_asks_for_its_own_enrichment(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)

    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text

    assert stored_versions(client, roadmap) == [V1, WITHOUT_DOCKER]
    assert f'hx-post="{roadmap}/versions/2/enrichment"' in page


# --- Runway, learning deadline and the deadline line (D28) ---------------------------------
# The python-backend path at 10 h/week: steps end after 20, 30, 60, 90, 120, 130 hours,
# that is in weeks 2, 3, 6, 9, 12, 13 from TODAY (7 Dec 2026).


def set_runway(client: TestClient, duration: str) -> None:
    assert client.post("/profile/runway", data={"duration": duration}).status_code == 200


def set_buffer(client: TestClient, roadmap_path: str, weeks: str) -> int:
    return client.post(f"{roadmap_path}/buffer", data={"buffer_weeks": weeks}).status_code


def buffer_of(page: str) -> dict[str, str]:
    (buffer,) = rows_without_skill(page, "data-buffer-weeks")
    return buffer


def after_deadline(page: str) -> list[int | str]:
    """The ids of the steps marked after the deadline, in page order."""
    return [
        skill
        for skill, step in rows(page, "data-step").items()
        if step.get("after-deadline") == "true"
    ]


def test_a_role_roadmap_defaults_to_an_eight_week_job_search_buffer_shown_as_a_guess(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")

    page = client.get(path).text

    assert buffer_of(page) == {"buffer-weeks": "8", "buffer-kind": "job-search"}
    assert "Job-search buffer" in page and "our guess" in page and "change it" in page.lower()
    # Runway ends 180 days out; minus 8 weeks: 124 days from 7 Dec 2026.
    assert 'data-learning-deadline="2027-04-10"' in page


def test_a_project_roadmap_defaults_to_a_four_week_launch_buffer(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    set_runway(client, "6 months")
    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": "Build a FastAPI service for my own product",
            "goal_type": "project",
            "hours_per_week": "10",
            "target_date": "",
            "preferred_format": "video",
        },
        headers=HTMX,
    )

    page = client.get(response.headers["HX-Redirect"]).text

    assert buffer_of(page) == {"buffer-weeks": "4", "buffer-kind": "launch"}
    assert "Launch buffer" in page
    assert 'data-learning-deadline="2027-05-08"' in page  # 180 days minus 4 weeks = day 152


def test_the_buffer_is_editable_per_roadmap_and_no_longer_a_guess_once_set(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")

    assert set_buffer(client, path, "12") == 200
    page = client.get(path).text

    assert buffer_of(page)["buffer-weeks"] == "12"
    assert 'data-learning-deadline="2027-03-13"' in page  # day 180 - 84 = day 96
    assert "our guess" not in page


@pytest.mark.parametrize("weeks", ["", "-1", "x", "53", "0.5"])
def test_an_unusable_buffer_is_refused_and_keeps_the_old_one(
    client: TestClient, today: date, weeks: str
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")

    assert set_buffer(client, path, weeks) == 422
    assert buffer_of(client.get(path).text)["buffer-weeks"] == "8"


def test_a_roadmap_without_a_runway_shows_no_buffer_and_uses_its_target_date(
    client: TestClient, today: date
) -> None:
    page = client.get(open_python_backend(client, "2027-03-01")).text

    assert "data-buffer-weeks" not in page and "data-learning-deadline" not in page
    assert "Behind your target date" in page
    assert after_deadline(page) == []


def test_clearing_the_runway_brings_back_the_target_date_behaviour(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client, "2027-03-01")
    set_runway(client, "6 months")
    client.post("/profile/runway/clear")

    page = client.get(path).text

    assert "data-learning-deadline" not in page
    assert "Behind your target date" in page


def test_a_path_that_fits_the_learning_deadline_has_no_deadline_line_and_no_shortfall(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")  # 17 weeks to the learning deadline; the path needs 14

    page = client.get(path).text

    assert "On track for your learning deadline" in page
    assert after_deadline(page) == []
    assert "data-deadline-line" not in page and "data-shortfall" not in page


def test_late_steps_stay_in_order_below_a_deadline_line_with_the_hours_that_would_fit(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "26 weeks")  # 182 days
    set_buffer(client, path, "15")  # learning deadline after 77 days: 11 weeks

    page = client.get(path).text

    steps = rows(page, "data-step")
    assert list(steps) == V1_ROWS  # same order
    # Weeks 12, 13 and 14 (the baseline step) pass week 11.
    assert after_deadline(page) == [POSTGRESQL, DOCKER, AI_CODING]
    step_list = page.index('id="step-list"')  # past the gap, which names the skills too
    line = page.index("data-deadline-line")
    assert (
        page.index(f'data-skill-id="{FASTAPI}"', step_list)
        < line
        < page.index(f'data-skill-id="{POSTGRESQL}"', step_list)
    )
    assert "after the deadline" in page
    (shortfall,) = rows_without_skill(page, "data-shortfall")
    assert shortfall == {"shortfall": "yes", "hours-per-week": "13", "lower-level": "no"}
    assert "13 hours a week would fit" in page  # ceil(140 / 11)
    # One level down for the late steps leaves 90 + 10 + 10 + 10 = 120 h, over the 110 h left.
    assert "lower target level" not in page


def test_the_shortfall_offers_a_lower_target_level_when_that_would_fit(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    # A profile at Beginner covers the baseline (the baseline cannot be excluded): 130 h
    # left, so one level down for the late steps is 110 h.
    add_custom_skill(client, AI_CODING, "Beginner", "1")
    set_runway(client, "26 weeks")
    set_buffer(client, path, "15")  # learning deadline after 11 weeks, 110 h at 10 a week

    page = client.get(path).text

    assert after_deadline(page) == [POSTGRESQL, DOCKER]
    (shortfall,) = rows_without_skill(page, "data-shortfall")
    assert shortfall == {"shortfall": "yes", "hours-per-week": "12", "lower-level": "fits"}
    assert "12 hours a week would fit" in page  # ceil(130 / 11)
    assert "A lower target level for the steps after the line would fit too." in page


def test_the_shortfall_offers_no_lower_level_when_it_would_not_fit_either(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "26 weeks")
    set_buffer(client, path, "22")  # learning deadline after 28 days: 4 weeks

    page = client.get(path).text

    assert after_deadline(page) == [REST_API, FASTAPI, POSTGRESQL, DOCKER, AI_CODING]
    (shortfall,) = rows_without_skill(page, "data-shortfall")
    assert shortfall == {"shortfall": "yes", "hours-per-week": "35", "lower-level": "no"}
    assert "35 hours a week would fit" in page  # ceil(140 / 4)
    assert "lower target level" not in page


def test_a_learning_deadline_in_the_past_has_every_step_late_and_no_hours_that_fit(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "4 weeks")
    set_buffer(client, path, "8")

    page = client.get(path).text

    assert len(after_deadline(page)) == 7
    (shortfall,) = rows_without_skill(page, "data-shortfall")
    assert shortfall["hours-per-week"] == "none"
    assert "hours a week would fit" not in page


def test_a_shortfall_no_hours_or_level_closes_names_a_longer_runway_or_a_smaller_buffer(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "4 weeks")
    set_buffer(client, path, "8")

    page = client.get(path).text

    assert "longer runway or a smaller buffer" in page


def test_a_shortfall_that_hours_close_does_not_name_the_runway_fallback(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "26 weeks")
    set_buffer(client, path, "22")

    assert "longer runway" not in client.get(path).text


# --- Runway age (#131): the stored end never moves, so the roadmap page shows its age ------


def come_back_on(client: TestClient, day: date) -> None:
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: day


def test_the_roadmap_page_shows_when_the_runway_was_set_and_asks_about_an_old_one(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")

    fresh = client.get(path).text
    assert 'data-runway-set-on="2026-12-07"' in fresh
    assert "set on 7 Dec 2026" in fresh
    assert "data-runway-stale" not in fresh

    come_back_on(client, date(2027, 1, 7))  # 31 days on
    page = client.get(path).text
    assert "Is your runway still 6 months?" in page
    assert f'action="{path}/runway/confirm"' in page


def test_a_passed_runway_says_so_on_the_roadmap_page(client: TestClient, today: date) -> None:
    path = open_python_backend(client)
    set_runway(client, "4 weeks")  # ends 4 Jan 2027

    come_back_on(client, date(2027, 1, 5))
    page = client.get(path).text

    assert 'data-runway-passed="2027-01-04"' in page
    assert "Your runway ended on" in page


@pytest.mark.parametrize(
    ("day", "learning_over"),
    [
        (date(2027, 4, 10), False),  # the learning deadline itself: still learning time
        (date(2027, 4, 11), True),
        (date(2027, 6, 5), True),  # the runway's last day
        (date(2027, 6, 6), False),  # the runway has ended: its own notice instead
    ],
)
def test_past_the_learning_deadline_the_roadmap_says_only_the_buffer_is_left(
    client: TestClient, today: date, day: date, learning_over: bool
) -> None:
    """#247: between the learning deadline and the runway's end, a notice says learning
    time is over, with the same suggestions as a path that is behind."""
    path = open_python_backend(client)
    set_runway(client, "6 months")  # ends 5 Jun 2027; learning deadline 10 Apr 2027

    come_back_on(client, day)
    page = client.get(path).text

    assert ('data-learning-over="2027-04-10"' in page) is learning_over
    if learning_over:
        assert "Your learning time ended on 10 Apr 2027" in page
        assert "only your job-search buffer is left" in page
        assert "until your runway ends on 5 Jun 2027" in page
        assert "longer runway or a smaller buffer" in page


@pytest.mark.parametrize("headers", [HTMX, {}], ids=["htmx", "no-htmx"])
def test_confirming_the_runway_on_the_roadmap_page_measures_the_path_again(
    client: TestClient, today: date, headers: dict[str, str]
) -> None:
    path = open_python_backend(client)
    set_runway(client, "6 months")  # ends 5 Jun 2027
    come_back_on(client, date(2027, 6, 6))
    assert after_deadline(client.get(path).text)  # every step is late

    confirmed = client.post(f"{path}/runway/confirm", headers=headers, follow_redirects=False)

    if headers:
        assert confirmed.status_code == 200
        page = confirmed.text
    else:
        assert confirmed.status_code == 303
        assert confirmed.headers["location"] == path
        page = client.get(path).text
    assert 'data-runway-set-on="2027-06-06"' in page
    assert "data-runway-passed" not in page
    # 180 days from 6 Jun 2027 is 3 Dec 2027; minus the 8-week job-search buffer.
    assert 'data-learning-deadline="2027-10-08"' in page
    assert after_deadline(page) == []  # 14 weeks of path fit again


# --- Target domain: the one domain a roadmap aims at, if any --------------------------------


def target_domain(page: str) -> str | None:
    """The target domain the roadmap page shows ("" when none), or None if it shows no slot."""
    found = re.search(r'data-target-domain="([^"]*)"', page)
    return found[1] if found else None


def set_target_domain(client: TestClient, roadmap: str, domain: str, **kwargs):
    return client.post(f"{roadmap}/target-domain", data={"domain": domain}, **kwargs)


def test_a_new_roadmap_has_no_target_domain(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    assert target_domain(client.get(roadmap).text) == ""


def test_a_target_domain_can_be_set_changed_and_cleared_later(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    set_target_domain(client, roadmap, "fintech", headers=HTMX)
    assert target_domain(client.get(roadmap).text) == "fintech"
    set_target_domain(client, roadmap, "healthtech", headers=HTMX)
    assert target_domain(client.get(roadmap).text) == "healthtech"
    response = set_target_domain(client, roadmap, "", headers=HTMX)

    assert response.status_code == 200
    assert target_domain(response.text) == ""
    assert target_domain(client.get(roadmap).text) == ""


@pytest.mark.parametrize(
    ("posted", "stored"),
    [
        ("fintech", "fintech"),
        ("  FinTech ", "fintech"),
        ("  Space   Tech ", "Space Tech"),
    ],
    ids=["list", "list-ignoring-case", "free-text-trimmed"],
)
def test_a_target_domain_is_a_list_entry_or_trimmed_free_text(
    client: TestClient, posted: str, stored: str
) -> None:
    roadmap = open_python_backend(client)

    set_target_domain(client, roadmap, posted, headers=HTMX)

    assert target_domain(client.get(roadmap).text) == stored


@pytest.mark.parametrize("domain", ["x" * 41, "y" * 100])
def test_a_too_long_target_domain_is_refused_and_the_old_one_stays(
    client: TestClient, domain: str
) -> None:
    roadmap = open_python_backend(client)
    set_target_domain(client, roadmap, "fintech", headers=HTMX)

    response = set_target_domain(client, roadmap, domain, headers=HTMX)

    assert response.status_code == 422
    assert "Enter a domain of 1 to 40 characters." in response.text
    assert target_domain(client.get(roadmap).text) == "fintech"


def test_a_target_domain_can_be_set_when_the_roadmap_is_created(client: TestClient) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps", data={"template_id": "python-backend", "target_domain": " FinTech"}
    )

    assert target_domain(response.text) == "fintech"


def test_a_free_text_goal_takes_a_target_domain_too(client: TestClient) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": "Build APIs with FastAPI",
            "goal_type": "project",
            "target_domain": "gaming",
        },
    )

    assert target_domain(response.text) == "gaming"


def test_the_goal_questions_ask_for_a_target_domain_and_keep_it_to_the_end(
    client: TestClient,
) -> None:
    create_developer(client)

    questions = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend", "target_domain": "edtech"}
    )

    assert 'name="target_domain"' in questions.text
    assert 'value="edtech"' in questions.text
    assert 'list="domain-options"' in questions.text


def test_an_invalid_target_domain_at_creation_refuses_the_goal_and_makes_no_roadmap(
    client: TestClient,
) -> None:
    create_developer(client)

    response = client.post(
        "/roadmaps",
        data={"template_id": "python-backend", "target_domain": "z" * 41},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert "Enter a domain of 1 to 40 characters." in response.text
    assert 'name="template_id"' in client.get("/profile").text  # no roadmap was made


def test_the_target_domain_works_with_plain_form_posts_and_no_javascript(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    response = set_target_domain(client, roadmap, "fintech", follow_redirects=False)
    refused = set_target_domain(client, roadmap, "q" * 41)

    assert response.status_code == 303
    assert response.headers["location"] == roadmap
    assert refused.status_code == 422
    assert "<html" in refused.text
    assert "Enter a domain of 1 to 40 characters." in refused.text
    assert target_domain(client.get(roadmap).text) == "fintech"


def test_the_target_domain_of_another_developers_roadmap_is_not_found(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    client.cookies.clear()
    create_developer(client, "Bo Example", "bo@example.com")

    response = set_target_domain(client, roadmap, "fintech", headers=HTMX)

    assert response.status_code == 404


def test_changing_domains_does_not_change_the_step_estimates_or_the_path_version(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    before = client.get(roadmap).text

    set_target_domain(client, roadmap, "fintech", headers=HTMX)
    client.post("/profile/domains", data={"domain": "healthtech", "years": "9"})
    set_target_domain(client, roadmap, "gaming", headers=HTMX)
    after = client.get(roadmap).text

    assert rows(after, "data-step") == rows(before, "data-step")
    assert re.search(r"data-path-version=\"(\d+)\"", after)
    assert re.findall(r'data-path-version="(\d+)"', after) == re.findall(
        r'data-path-version="(\d+)"', before
    )


# --- Market snapshot: a role goal follows market demand (D30) ------------------------------
# Python backend at 10 h/week. Docker is asked for by 21 of 26 posts, PostgreSQL by 11,
# REST API by 5, FastAPI by 3, Git by 2; the template puts Git first.

DEMAND = {"Docker": 21, "PostgreSQL": 11, "REST API": 5, "FastAPI": 3, "Git": 2}


def search_posts(
    client: TestClient, count: int = 26, mentions: dict[str, int] | None = None
) -> FakeMarketSearch:
    fake = FakeMarketSearch(job_post_results(count, DEMAND if mentions is None else mentions))
    use_market_search(client, fake)
    return fake


def refresh_market(client: TestClient, path: str) -> httpx2.Response:
    return client.post(f"{path}/market", headers=HTMX)


def test_a_role_goal_with_enough_posts_follows_market_demand_parents_first(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)

    assert refresh_market(client, path).status_code == 200

    steps = rows(client.get(path).text, "data-step")
    assert list(steps) == [DOCKER, POSTGRESQL, API, REST_API, FASTAPI, GIT, AI_CODING]


def market_page(client: TestClient, path: str) -> str:
    return client.get(path).text


def test_the_page_lists_the_posts_behind_the_numbers_and_each_skills_count_and_share(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)

    page = market_page(client, path)

    posts = rows_without_skill(page, "data-market-post")
    assert len(posts) == 26
    assert posts[0] == {
        "market-post": "",
        "company": "Company0",
        "title": "Backend Engineer company0",
        "site": "greenhouse.io",
        "published": "",
    }
    assert 'href="https://boards.greenhouse.io/company0/jobs/0"' in page
    assert "Demand: required counts 1, nice to have ½. Share = demand ÷ posts." in page
    skills = rows(page, "data-market-skill")
    assert skills[DOCKER] == {
        "market-skill": "",
        "required": "21",
        "nice": "0",
        "count": "21",
        "percent": "81",
    }
    assert skills[GIT]["count"] == "2" and skills[GIT]["percent"] == "8"


def test_with_fewer_posts_than_the_minimum_the_template_priority_stays_and_a_notice_says_so(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client, 15)
    refresh_market(client, path)

    page = market_page(client, path)

    assert list(rows(page, "data-step")) == [
        GIT,
        API,
        REST_API,
        FASTAPI,
        POSTGRESQL,
        DOCKER,
        AI_CODING,
    ]
    assert len(rows_without_skill(page, "data-market-post")) == 15  # still listed
    (notice,) = rows_without_skill(page, "data-market-notice")
    assert notice["found"] == "15" and notice["minimum"] == "20"
    assert "15 posts" in page and "minimum of 20" in page
    (explanation,) = rows_without_skill(page, "data-market-explanation")
    assert (explanation["margin"], explanation["found"], explanation["recommended"]) == (
        "22",
        "15",
        "15",
    )


def test_enough_posts_show_the_explanation_without_a_notice(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)

    page = market_page(client, path)

    assert rows_without_skill(page, "data-market-notice") == []
    (explanation,) = rows_without_skill(page, "data-market-explanation")
    assert explanation["recommended"] == "26"


def set_minimum(client: TestClient, path: str, value: str) -> httpx2.Response:
    return client.post(f"{path}/market-minimum", data={"minimum": value}, headers=HTMX)


def minimum_of(page: str) -> str:
    (summary,) = rows_without_skill(page, "data-market-minimum")
    return summary["market-minimum"]


def test_a_lower_minimum_lets_fewer_posts_order_the_path_with_no_new_search(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    fake = search_posts(client, 15)
    refresh_market(client, path)
    assert minimum_of(market_page(client, path)) == "20"

    response = set_minimum(client, path, "15")

    assert response.status_code == 200
    page = market_page(client, path)
    assert minimum_of(page) == "15"
    assert list(rows(page, "data-step")) == [
        DOCKER,
        POSTGRESQL,
        API,
        REST_API,
        FASTAPI,
        GIT,
        AI_CODING,
    ]
    assert rows_without_skill(page, "data-market-notice") == []
    assert len(fake.searches) == 3  # the three searches of the one check


@pytest.mark.parametrize("value", ["9", "51", "abc", "", "-10", "20.5"])
def test_a_minimum_outside_10_to_50_is_refused_and_nothing_changes(
    client: TestClient, today: date, value: str
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)

    response = set_minimum(client, path, value)

    assert response.status_code == 422
    assert "from 10 to 50" in response.text
    assert minimum_of(market_page(client, path)) == "20"


@pytest.mark.parametrize("value", ["10", "50"])
def test_the_ends_of_the_minimum_range_are_accepted(
    client: TestClient, today: date, value: str
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)

    assert set_minimum(client, path, value).status_code == 200
    assert minimum_of(market_page(client, path)) == value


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


def searched(page: str) -> dict[str, str]:
    (summary,) = rows_without_skill(page, "data-market-search")
    return summary


def test_too_few_posts_for_the_target_domain_widen_to_domain_experience_then_the_role_alone(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    client.post("/profile/domains", data={"domain": "Space Tech", "years": "3"})
    client.post(f"{path}/target-domain", data={"domain": "fintech"})
    fake = thin_fintech(client)

    refresh_market(client, path)

    page = market_page(client, path)
    assert searched(page)["market-search"] == "role alone"
    assert len(rows_without_skill(page, "data-market-post")) == 26
    assert fake.queries[::3] == [
        "Python backend fintech remote",
        "Python backend Space Tech remote",
        "Python backend remote",
    ]
    (notice,) = rows_without_skill(page, "data-market-notice")
    assert notice["widened"] == "yes"
    assert "the role alone" in page and "fintech" in page


def test_enough_posts_for_the_domain_experience_stop_the_widening_there(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    client.post("/profile/domains", data={"domain": "Space Tech", "years": "3"})
    client.post(f"{path}/target-domain", data={"domain": "fintech"})
    fake = thin_fintech(client)
    fake.by_query["Space Tech"] = job_post_results(22, DEMAND, company="space")

    refresh_market(client, path)

    page = market_page(client, path)
    assert searched(page)["market-search"] == "domain experience"
    assert len(fake.searches) == 6
    (notice,) = rows_without_skill(page, "data-market-notice")
    assert notice["widened"] == "yes"


def test_a_domain_experience_that_is_the_target_domain_in_other_case_is_not_searched_twice(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    client.post("/profile/domains", data={"domain": "Space Tech", "years": "3"})
    client.post(f"{path}/target-domain", data={"domain": "space  tech"})
    fake = thin_fintech(client)
    fake.by_query = {"space tech": job_post_results(4, DEMAND, company="space")}

    refresh_market(client, path)

    assert fake.queries[::3] == ["Python backend space tech remote", "Python backend remote"]


def test_a_search_that_needed_no_widening_has_no_notice(client: TestClient, today: date) -> None:
    path = open_python_backend(client)
    client.post(f"{path}/target-domain", data={"domain": "fintech"})
    fake = thin_fintech(client)
    fake.by_query["fintech"] = job_post_results(24, DEMAND, company="fin")

    refresh_market(client, path)

    page = market_page(client, path)
    assert searched(page)["market-search"] == "target domain"
    assert rows_without_skill(page, "data-market-notice") == []


def test_the_page_asks_for_the_market_snapshot_by_itself_until_there_is_one(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)

    assert f'hx-post="{path}/market" hx-trigger="load"' in client.get(path).text
    refresh_market(client, path)

    assert (
        'hx-trigger="load" class="mb-4 text-sm text-slate-500">Checking'
        not in client.get(path).text
    )


def test_a_re_plan_reuses_the_stored_snapshot_with_no_new_search(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    fake = search_posts(client)
    refresh_market(client, path)
    searches = len(fake.searches)

    client.post(
        "/profile/skills", data={"skill_id": str(DOCKER), "level": "Beginner", "years": "1"}
    )
    page = client.get(path).text

    assert len(fake.searches) == searches
    assert list(rows(page, "data-step")) == [POSTGRESQL, API, REST_API, FASTAPI, GIT, AI_CODING]


def test_a_refresh_searches_again_and_the_path_diff_says_how_demand_moved(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)
    fake = search_posts(client, 26, {"Docker": 3, "PostgreSQL": 13, "Git": 26})

    response = refresh_market(client, path)

    assert response.status_code == 200
    assert len(fake.searches) == 3
    page = client.get(path).text
    assert list(rows(page, "data-step")) == [
        GIT,
        POSTGRESQL,
        DOCKER,
        API,
        REST_API,
        FASTAPI,
        AI_CODING,
    ]
    reasons = {skill: change["reason"] for skill, change in rows(page, "data-change").items()}
    assert reasons[DOCKER] == "market demand moved from 81% to 12% of job posts"
    assert reasons[GIT] == "market demand moved from 8% to 100% of job posts"
    assert reasons[POSTGRESQL] == "market demand moved from 42% to 50% of job posts"


def test_the_first_snapshot_re_plan_says_how_often_the_market_asks_for_a_skill(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    client.get(path)
    search_posts(client)

    refresh_market(client, path)

    reasons = {
        skill: change["reason"]
        for skill, change in rows(client.get(path).text, "data-change").items()
    }
    assert reasons[DOCKER] == "market demand: in 81% of job posts"


def test_a_snapshot_older_than_30_days_offers_a_refresh_and_a_fresh_one_does_not(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)
    assert rows_without_skill(client.get(path).text, "data-market-offer") == []

    app = cast(FastAPI, client.app)
    app.dependency_overrides[get_today] = lambda: TODAY + timedelta(days=30)
    assert rows_without_skill(client.get(path).text, "data-market-offer") == []
    app.dependency_overrides[get_today] = lambda: TODAY + timedelta(days=31)
    (offer,) = rows_without_skill(client.get(path).text, "data-market-offer")

    assert offer["market-offer"] == "31"


def test_without_a_tavily_key_an_old_snapshot_offers_no_refresh(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)
    use_market_search(client, None)  # the key is gone: nothing could refresh it (#209)
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: TODAY + timedelta(days=31)

    page = client.get(path).text

    assert 'data-market-search="' in page  # the snapshot still shows
    assert rows_without_skill(page, "data-market-offer") == []


def test_a_project_goal_is_not_searched(client: TestClient, today: date) -> None:
    create_developer(client)
    fake = search_posts(client)
    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": "Build a FastAPI service for my own product",
            "goal_type": "project",
            "hours_per_week": "10",
            "target_date": "",
            "preferred_format": "video",
        },
        headers=HTMX,
    )
    path = response.headers["HX-Redirect"]

    answer = refresh_market(client, path)

    assert answer.status_code == 200
    assert fake.searches == []
    page = client.get(path).text
    assert 'id="market"' not in page and "data-market-auto" not in page


def test_changing_the_target_domain_makes_the_page_ask_for_a_new_snapshot(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    fake = search_posts(client)
    refresh_market(client, path)
    assert "data-market-auto" not in client.get(path).text

    client.post(f"{path}/target-domain", data={"domain": "fintech"})

    page = client.get(path).text
    assert "data-market-auto" in page
    refresh_market(client, path)
    assert fake.queries[-1] == "Python backend fintech remote"
    page = client.get(path).text
    assert "data-market-auto" not in page
    assert searched(page)["query"] == "Python backend fintech remote"


def test_saving_a_new_target_domain_over_htmx_asks_for_the_refresh_in_its_answer(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client)
    refresh_market(client, path)

    answer = client.post(f"{path}/target-domain", data={"domain": "fintech"}, headers=HTMX)

    assert f'hx-post="{path}/market"' in answer.text
    refresh_market(client, path)  # the snapshot now is for fintech

    same = client.post(f"{path}/target-domain", data={"domain": " FinTech "}, headers=HTMX)

    assert same.status_code == 200
    assert f'hx-post="{path}/market"' not in same.text


def ai_tips(page: str) -> list[tuple[str, str]]:
    """Each step's AI pairing tip as (source, text), in page order."""
    return re.findall(r'data-ai-tip="(\w+)".*?<dd class="inline">(.*?)</dd>', page, flags=re.DOTALL)


def test_every_step_shows_one_ai_pairing_tip_fixed_for_its_target_level(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    tips = ai_tips(page)

    assert len(tips) == 7
    assert {source for source, _ in tips} == {"fixed"}  # no AI has written them yet
    assert tips[0][1].startswith("Write your own attempt first")  # Git: Intermediate
    assert tips[1][1].startswith("Ask your AI assistant to explain")  # API: Beginner


def test_every_template_checkpoint_says_ai_help_is_allowed(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    assert page.count("AI help is allowed.") == 7


def test_the_baseline_skill_joins_the_market_ranking_but_stays_at_beginner(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    search_posts(client, 26, {**DEMAND, AI_CODING: 26})

    refresh_market(client, path)

    steps = rows(client.get(path).text, "data-step")
    assert next(iter(steps)) == AI_CODING
    assert steps[AI_CODING]["target"] == "Beginner"


# --- Target companies: up to 5 per roadmap, searched on their own hiring pages (#111) -------


def add_company(client: TestClient, path: str, name: str, domain: str = "") -> httpx2.Response:
    return client.post(
        f"{path}/target-companies", data={"name": name, "domain": domain}, headers=HTMX
    )


def companies(page: str) -> dict[str, dict[str, str]]:
    """The target companies the market panel lists, by name, with their data attributes."""
    return {
        row.pop("target-company"): row for row in rows_without_skill(page, "data-target-company=")
    }


def remove_company(client: TestClient, path: str, name: str) -> httpx2.Response:
    company_id = companies(client.get(path).text)[name]["company-id"]
    return client.post(f"{path}/target-companies/{company_id}/delete", headers=HTMX)


def test_up_to_five_target_companies_can_be_added_and_removed_and_a_sixth_is_refused(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    for name in ("CareLink", "Pulsewise", "Medly", "Nordbank", "Shipfast"):
        assert add_company(client, path, name).status_code == 200

    refused = add_company(client, path, "Sixth Co")

    assert refused.status_code == 422
    assert "Up to 5 target companies" in refused.text
    assert list(companies(client.get(path).text)) == [
        "CareLink",
        "Pulsewise",
        "Medly",
        "Nordbank",
        "Shipfast",
    ]
    assert remove_company(client, path, "Medly").status_code == 200
    assert add_company(client, path, "Sixth Co").status_code == 200
    assert list(companies(client.get(path).text)) == [
        "CareLink",
        "Pulsewise",
        "Nordbank",
        "Shipfast",
        "Sixth Co",
    ]


TERRAFORM, KUBERNETES = 152, 88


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
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink", "healthtech")
    add_company(client, path, "Pulsewise", "healthtech")
    search_companies(client)

    refresh_market(client, path)

    page = market_page(client, path)
    listed = companies(page)
    assert listed["CareLink"]["status"] == "found" and listed["CareLink"]["posts"] == "3"
    assert listed["Pulsewise"]["status"] == "none" and listed["Pulsewise"]["posts"] == "0"
    assert "no current posts found" in page
    posts = rows_without_skill(page, "data-company-post")
    assert [post["company"] for post in posts] == ["CareLink"] * 3
    assert posts[0]["title"] == "Backend Engineer 0"
    assert 'href="https://job-boards.greenhouse.io/carelink/jobs/0"' in page
    asked = rows(page, "data-company-skill")
    assert set(asked) == {FASTAPI, TERRAFORM}
    assert asked[TERRAFORM] == {"company-skill": "CareLink", "posts": "3"}
    assert len(rows_without_skill(page, "data-market-post")) == 26  # a separate group


def test_target_company_posts_never_change_the_step_order(client: TestClient, today: date) -> None:
    path = open_python_backend(client)
    fake = search_companies(client)
    fake.by_query["CareLink"] = hiring_page_results("CareLink", 20, ["Git", "Kubernetes"])
    refresh_market(client, path)
    order_without = list(rows(client.get(path).text, "data-step"))
    add_company(client, path, "CareLink")

    refresh_market(client, path)

    page = client.get(path).text
    assert companies(page)["CareLink"]["posts"] == "20"
    assert list(rows(page, "data-step")) == order_without
    assert order_without[0] == DOCKER


def test_skills_target_companies_ask_for_are_market_suggestions_marked_with_their_names(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink")
    add_company(client, path, "Pulsewise")
    fake = search_companies(client)
    fake.by_query["Pulsewise"] = hiring_page_results("Pulsewise", 1, ["Terraform", "Kubernetes"])

    refresh_market(client, path)

    page = market_page(client, path)
    suggestions = rows(page, "data-market-suggestion")
    assert suggestions[TERRAFORM]["companies"] == "CareLink, Pulsewise"
    assert suggestions[KUBERNETES]["companies"] == "Pulsewise"
    assert "asked for by CareLink, Pulsewise" in page
    assert FASTAPI not in suggestions  # a target skill: never suggested
    assert next(iter(rows(page, "data-step"))) == DOCKER  # nothing added by itself


def domain_suggestion(page: str) -> str | None:
    found = re.search(r'data-domain-suggestion="([^"]*)"', page)
    return found[1] if found else None


def test_a_domain_shared_by_target_companies_is_suggested_as_the_target_domain_never_set(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink", "healthtech")
    assert domain_suggestion(client.get(path).text) is None  # one company shares nothing
    add_company(client, path, "Nordbank", "fintech")
    add_company(client, path, "Pulsewise", "HealthTech")

    page = client.get(path).text

    assert domain_suggestion(page) == "healthtech"
    assert "Your target companies share healthtech" in page
    assert target_domain(page) == ""  # suggested, never set
    set_target_domain(client, path, "healthtech")
    assert domain_suggestion(client.get(path).text) is None


def test_a_new_target_company_asks_for_a_new_snapshot_and_a_removed_one_does_not(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    fake = search_companies(client)
    refresh_market(client, path)

    answer = add_company(client, path, "CareLink")

    assert f'hx-post="{path}/market" hx-trigger="load"' in answer.text
    assert companies(answer.text)["CareLink"]["status"] == "pending"
    assert "data-market-auto" in client.get(path).text
    refresh_market(client, path)
    assert "CareLink Python backend remote" in fake.queries
    assert "data-market-auto" not in client.get(path).text
    assert "data-market-auto" not in remove_company(client, path, "CareLink").text


def test_naming_a_company_again_with_five_named_keeps_it_as_it_is(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    for name in ("CareLink", "Pulsewise", "Medly", "Nordbank", "Shipfast"):
        add_company(client, path, name)

    again = add_company(client, path, "care-link")

    assert again.status_code == 200
    assert "Up to 5 target companies" not in again.text
    assert list(companies(client.get(path).text)) == [
        "CareLink",
        "Pulsewise",
        "Medly",
        "Nordbank",
        "Shipfast",
    ]


def test_a_company_removed_and_named_again_is_new_and_asks_for_a_new_snapshot(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink")
    search_companies(client)
    refresh_market(client, path)
    remove_company(client, path, "CareLink")

    answer = add_company(client, path, "CareLink")

    assert companies(answer.text)["CareLink"]["status"] == "pending"
    assert rows_without_skill(answer.text, "data-company-post") == []
    assert f'hx-post="{path}/market" hx-trigger="load"' in answer.text


def test_a_company_removed_during_the_market_check_has_no_posts_and_named_again_is_new(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink")
    fake = search_companies(client)
    engine = cast(FastAPI, client.app).state.engine

    async def removed_meanwhile(search: PostSearch) -> object:
        if "CareLink" in search.query:  # removed in another tab while its search runs
            with Session(engine) as other:
                company = other.exec(select(TargetCompany)).one()
                other.delete(company)
                other.commit()
        return await fake(search)

    use_market_search(client, removed_meanwhile)
    refresh_market(client, path)

    answer = add_company(client, path, "CareLink")

    assert companies(answer.text)["CareLink"]["status"] == "pending"
    assert rows_without_skill(answer.text, "data-company-post") == []


def add_pulsewise_with_its_board(client: TestClient, path: str) -> httpx2.Response:
    """Pulsewise, named with its job board "pwhealth" (#170): its posts are PWHealth's."""
    return client.post(
        f"{path}/target-companies", data={"name": "Pulsewise", "board": "pwhealth"}, headers=HTMX
    )


@pytest.mark.parametrize("removed", ["Pulsewise", "CareLink"])
def test_a_company_with_a_job_board_keeps_its_posts_only_while_it_is_named(
    client: TestClient, today: date, removed: str
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink")
    add_pulsewise_with_its_board(client, path)
    fake = search_companies(client)
    fake.by_query["Pulsewise"] = hiring_page_results("PWHealth", 2, ["FastAPI"])
    engine = cast(FastAPI, client.app).state.engine

    async def removed_meanwhile(search: PostSearch) -> object:
        if removed in search.query:  # removed in another tab while its search runs
            with Session(engine) as other:
                company = other.exec(select(TargetCompany).filter_by(name=removed)).one()
                other.delete(company)
                other.commit()
        return await fake(search)

    use_market_search(client, removed_meanwhile)
    refresh_market(client, path)

    if removed == "Pulsewise":  # named again: not searched yet, none of its old posts
        listed = companies(add_pulsewise_with_its_board(client, path).text)
        assert listed["Pulsewise"]["status"] == "pending"
        assert listed["Pulsewise"]["posts"] == "0"
    else:  # still named: its board's posts stand
        listed = companies(market_page(client, path))
        assert list(listed) == ["Pulsewise"]
        assert listed["Pulsewise"]["status"] == "found" and listed["Pulsewise"]["posts"] == "2"


def test_long_post_titles_are_cut_to_120_characters_for_market_and_company_posts(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink")
    long_title = "Senior Backend Engineer " + "and more " * 40
    market_post = {**job_post_results(1, DEMAND)[0], "title": long_title}
    company_post = {**hiring_page_results("CareLink", 1, ["Git"])[0], "title": long_title}
    use_market_search(
        client, FakeMarketSearch([market_post], by_query={"CareLink": [company_post]})
    )

    refresh_market(client, path)

    page = client.get(path).text
    titles = [
        row["title"]
        for marker in ("data-market-post", "data-company-post")
        for row in rows_without_skill(page, marker)
    ]
    assert len(titles) == 2
    for title in titles:
        assert 100 < len(title) <= 120
        assert title.startswith("Senior Backend Engineer and more") and title.endswith("…")


def test_a_company_name_and_a_post_title_with_markup_are_shown_escaped(
    client: TestClient, today: date
) -> None:
    payload = "<img src=x onerror=alert(1)>"
    path = open_python_backend(client)
    add_company(client, path, payload)
    add_company(client, path, "CareLink")
    company_post = {**hiring_page_results("CareLink", 1, ["Git"])[0], "title": f"Dev {payload}"}
    use_market_search(
        client,
        FakeMarketSearch(job_post_results(26, DEMAND), by_query={"CareLink": [company_post]}),
    )

    refresh_market(client, path)

    page = client.get(path).text
    assert payload not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert len(rows_without_skill(page, "data-company-post")) == 1


# --- Matching a company's posts when its job-board address differs from its name (#170) ---


def test_a_job_board_slug_that_starts_the_typed_name_finds_the_company_s_posts(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    add_company(client, path, "CareLink Health")  # its board is boards.greenhouse.io/carelink
    search_companies(client)

    refresh_market(client, path)

    listed = companies(market_page(client, path))
    assert listed["CareLink Health"]["status"] == "found"
    assert listed["CareLink Health"]["posts"] == "3"


@pytest.mark.parametrize(
    ("named", "owner", "other"),
    [
        (("Care", "CareLink Health"), "CareLink Health", "Care"),  # 8 characters beat 4
        (("CareLink Health", "CareLink"), "CareLink", "CareLink Health"),  # the same key wins
    ],
)
def test_two_named_companies_never_claim_the_same_post_and_the_longest_match_wins(
    client: TestClient, today: date, named: tuple[str, str], owner: str, other: str
) -> None:
    path = open_python_backend(client)
    for name in named:
        add_company(client, path, name)
    # Both companies' searches find CareLink's posts at boards.greenhouse.io/carelink.
    use_market_search(
        client,
        FakeMarketSearch(
            job_post_results(26, DEMAND),
            by_query={"Care": hiring_page_results("CareLink", 3, ["FastAPI"])},
        ),
    )

    refresh_market(client, path)

    page = market_page(client, path)
    listed = companies(page)
    assert listed[owner]["posts"] == "3"
    assert listed[other]["status"] == "none"
    posts = rows_without_skill(page, "data-company-post")
    assert [post["company"] for post in posts] == [owner] * 3


@pytest.mark.parametrize(
    "board",
    ["https://boards.greenhouse.io/pw-health/jobs/12", "jobs.lever.co/pwhealth", "pwhealth"],
)
def test_a_job_board_given_with_a_company_matches_its_posts_instead_of_its_name(
    client: TestClient, today: date, board: str
) -> None:
    path = open_python_backend(client)
    added = client.post(
        f"{path}/target-companies", data={"name": "Pulsewise", "board": board}, headers=HTMX
    )
    use_market_search(
        client,
        FakeMarketSearch(
            job_post_results(26, DEMAND),
            by_query={"Pulsewise": hiring_page_results("PWHealth", 2, ["FastAPI"])},
        ),
    )

    refresh_market(client, path)

    assert added.status_code == 200
    listed = companies(market_page(client, path))
    assert listed["Pulsewise"]["board"] == "pwhealth"
    assert listed["Pulsewise"]["status"] == "found" and listed["Pulsewise"]["posts"] == "2"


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
    path = open_python_backend(client)

    refused = client.post(f"{path}/target-companies", data={"name": "Pulsewise", "board": board})

    assert refused.status_code == 422
    assert "Enter a job-board address on greenhouse.io, lever.co or ashbyhq.com" in refused.text
    assert companies(refused.text) == {}


# --- Product needs: a project goal follows what its first version cannot ship without ------
# Ana's clinic booking app at 10 h/week; no chat model at creation, so the goal falls back to
# the Python backend template, whose priority starts with Git.

CLINIC = "A booking app for small clinics, with a FastAPI backend"


def open_clinic_project(client: TestClient, **form: str) -> str:
    """The Python backend profile of `open_python_backend` with a project goal; returns the
    roadmap page's path."""
    create_developer(client)
    add_graph_skill(client, PYTHON, "Advanced", "4")
    add_graph_skill(client, SQL, "Intermediate", "2")
    add_graph_skill(client, GIT, "Beginner", "1")
    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": CLINIC,
            "goal_type": "project",
            "hours_per_week": "10",
            "preferred_format": "reading",
            **form,
        },
        headers=HTMX,
    )
    return response.headers["HX-Redirect"]


def rank_needs(client: TestClient, *needs: str) -> FakeChatModel:
    """Serve a chat model that ranks `needs` as the project's product needs."""
    model = FakeChatModel(answer=ProductNeedsAnswer(needs=list(needs)))
    use_chat_models(client, model)
    return model


def refresh_needs(client: TestClient, path: str) -> httpx2.Response:
    return client.post(f"{path}/product-needs", headers=HTMX)


def test_a_project_goal_follows_its_product_needs_parents_first_and_searches_no_jobs(
    client: TestClient, today: date
) -> None:
    path = open_clinic_project(client)
    market = search_posts(client)
    assert list(rows(client.get(path).text, "data-step")) == [
        GIT,
        API,
        REST_API,
        FASTAPI,
        POSTGRESQL,
        DOCKER,
        AI_CODING,
    ]
    rank_needs(client, "FastAPI", "PostgreSQL", "REST API")

    assert refresh_needs(client, path).status_code == 200

    page = client.get(path).text
    assert list(rows(page, "data-step")) == [
        FASTAPI,
        POSTGRESQL,
        API,
        REST_API,
        GIT,
        DOCKER,
        AI_CODING,
    ]
    assert market.searches == []
    assert 'id="market"' not in page


# --- A new stack: "for a job, or to build something?" picks the priority source (#112) ------

JOB_OR_BUILD = "For a job, or to build something?"
NEW_STACK = "Move to Python backend work with FastAPI"


@pytest.mark.parametrize(
    ("goal_type", "asked"), [("new stack", True), ("role", False), ("project", False)]
)
def test_only_a_new_stack_goal_asks_for_a_job_or_to_build_something(
    client: TestClient, goal_type: str, asked: bool
) -> None:
    create_developer(client)

    form = client.post(
        "/roadmaps/questions", data={"goal_text": NEW_STACK, "goal_type": goal_type}, headers=HTMX
    ).text

    assert (JOB_OR_BUILD in form) is asked
    assert ('name="purpose" value="job"' in form) is asked
    assert ('name="purpose" value="build"' in form) is asked


def open_new_stack(client: TestClient, purpose: str) -> str:
    create_developer(client)
    set_runway(client, "6 months")
    response = client.post(
        "/roadmaps/free-text",
        data={
            "goal_text": NEW_STACK,
            "goal_type": "new stack",
            "hours_per_week": "10",
            "purpose": purpose,
        },
        headers=HTMX,
    )
    return response.headers["HX-Redirect"]


def test_a_new_stack_for_a_job_follows_market_demand_with_a_job_search_buffer(
    client: TestClient, today: date
) -> None:
    path = open_new_stack(client, "job")
    market = search_posts(client)

    page = client.get(path).text
    refresh_market(client, path)

    assert buffer_of(page) == {"buffer-weeks": "8", "buffer-kind": "job-search"}
    assert 'id="market"' in page and 'id="product-needs"' not in page
    assert {search.query for search in market.searches} == {"Python backend remote"}


def test_a_new_stack_to_build_something_follows_product_needs_with_a_launch_buffer(
    client: TestClient, today: date
) -> None:
    path = open_new_stack(client, "build")
    market = search_posts(client)
    rank_needs(client, "Docker")

    page = client.get(path).text
    refresh_needs(client, path)

    assert buffer_of(page) == {"buffer-weeks": "4", "buffer-kind": "launch"}
    assert 'id="product-needs"' in page and 'id="market"' not in page
    assert next(iter(rows(client.get(path).text, "data-step"))) == DOCKER
    assert market.searches == []


def test_a_new_stack_with_no_answer_counts_as_a_job_as_before_the_question(
    client: TestClient, today: date
) -> None:
    page = client.get(open_new_stack(client, "")).text

    assert buffer_of(page) == {"buffer-weeks": "8", "buffer-kind": "job-search"}


def test_an_unknown_answer_to_job_or_build_is_refused_and_makes_no_roadmap(
    client: TestClient, today: date
) -> None:
    create_developer(client)
    response = client.post(
        "/roadmaps/free-text",
        data={"goal_text": NEW_STACK, "goal_type": "new stack", "purpose": "hobby"},
        headers=HTMX,
    )

    assert response.status_code == 422
    assert "Choose whether this new stack is for a job or to build something." in response.text
    assert "HX-Redirect" not in response.headers


# --- Product needs follow the snapshot rule: stored, reused, refreshed (#112) ---------------


def test_the_page_asks_for_the_product_needs_by_itself_until_they_are_ranked(
    client: TestClient, today: date
) -> None:
    path = open_clinic_project(client)
    rank_needs(client, "FastAPI")

    assert f'hx-post="{path}/product-needs" hx-trigger="load"' in client.get(path).text
    refresh_needs(client, path)

    assert "data-needs-auto" not in client.get(path).text


def test_the_first_ranking_says_why_each_step_moved(client: TestClient, today: date) -> None:
    path = open_clinic_project(client)
    client.get(path)
    rank_needs(client, "FastAPI", "PostgreSQL")

    refresh_needs(client, path)

    reasons = {
        skill: change["reason"]
        for skill, change in rows(client.get(path).text, "data-change").items()
    }
    assert reasons[FASTAPI] == "product needs: #1 for your first version"
    assert reasons[POSTGRESQL] == "product needs: #2 for your first version"


def test_a_re_plan_reuses_the_stored_product_needs_with_no_new_ai_call(
    client: TestClient, today: date
) -> None:
    path = open_clinic_project(client)
    model = rank_needs(client, "FastAPI", "PostgreSQL", "REST API")
    refresh_needs(client, path)
    calls = len(model.received)

    client.post(
        "/profile/skills", data={"skill_id": str(DOCKER), "level": "Beginner", "years": "1"}
    )
    page = client.get(path).text

    assert len(model.received) == calls
    assert "data-needs-auto" not in page
    assert list(rows(page, "data-step")) == [FASTAPI, POSTGRESQL, API, REST_API, GIT, AI_CODING]


def test_a_new_project_description_ranks_the_needs_again_and_the_diff_says_why(
    client: TestClient, today: date
) -> None:
    path = open_clinic_project(client)
    rank_needs(client, "FastAPI", "PostgreSQL")
    refresh_needs(client, path)
    model = rank_needs(client, "PostgreSQL", "Docker")

    answer = client.post(
        f"{path}/description",
        data={"description": "A booking app for clinics that must keep working offline"},
        headers=HTMX,
    )

    assert answer.status_code == 200
    assert f'hx-post="{path}/product-needs" hx-trigger="load"' in answer.text
    refresh_needs(client, path)
    assert "must keep working offline" in "".join(model.received)
    page = client.get(path).text
    assert list(rows(page, "data-step"))[:2] == [POSTGRESQL, DOCKER]
    reasons = {skill: change["reason"] for skill, change in rows(page, "data-change").items()}
    assert reasons[POSTGRESQL] == (
        "project description changed, product needs: moved from #2 to #1 for your first version"
    )
    assert reasons[FASTAPI] == (
        "project description changed, product needs: not needed for your first version"
    )
    assert 'data-project-description="A booking app for clinics' in page


@pytest.mark.parametrize("description", ["", "   ", "x" * 301, "A shop\x00"])
def test_an_unusable_project_description_is_refused_and_the_old_one_stays(
    client: TestClient, today: date, description: str
) -> None:
    path = open_clinic_project(client)

    answer = client.post(f"{path}/description", data={"description": description}, headers=HTMX)

    assert answer.status_code == 422
    assert "Describe your project in 1 to 300 characters." in answer.text
    assert f'data-project-description="{CLINIC}"' in client.get(path).text


@pytest.mark.parametrize("goal_type", ["role", "project"])
def test_only_a_new_stack_keeps_an_answer_to_job_or_build(
    client: TestClient, today: date, goal_type: str
) -> None:
    create_developer(client)

    client.post(
        "/roadmaps/free-text",
        data={"goal_text": NEW_STACK, "goal_type": goal_type, "purpose": "build"},
        headers=HTMX,
    )

    with Session(cast(FastAPI, client.app).state.engine) as session:
        (roadmap,) = session.exec(select(Roadmap)).all()
    assert roadmap.goal_type == GoalType(goal_type)
    assert roadmap.purpose is None


# --- Slow buttons show they are working (#188) ------------------------------------------

GOAL_BUSY_TEXTS = {"role": "role", "project": "project", "new stack": "stack"}


def goal_buttons(page: str) -> list[str]:
    return opening_tags(page, 'hx-post="/roadmaps/questions"')


def free_text_button(page: str) -> str:
    (button,) = [tag for tag in goal_buttons(page) if "template_id" not in tag]
    return button


def test_every_goal_button_disables_all_of_them_and_a_double_click_sends_one_request(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    buttons = goal_buttons(page)
    assert len(buttons) == 7  # six goal templates and the free-text goal
    for button in buttons:
        assert button.startswith("<button")
        assert 'hx-sync="closest form:drop"' in button
        assert 'hx-disabled-elt="#goal-panel button"' in button


def test_a_goal_button_sends_invalid_answers_and_the_panel_shows_the_servers_error(
    client: TestClient,
) -> None:
    create_developer(client)
    page = client.get("/profile").text
    buttons = goal_buttons(page)
    # htmx 2.0.4 never shows the browser's bubble: a halted validation would show nothing.
    assert len(buttons) == 7 and not any("hx-validate" in button for button in buttons)
    button = opening_tags(page, 'value="python-backend"')[0]
    url = re.search(r'hx-post="([^"]+)"', button)
    target = re.search(r'hx-target="([^"]+)"', page[: page.index(button)].rsplit("<form", 1)[1])
    assert url is not None and target is not None and target[1] == "#goal-panel"

    response = client.post(
        url[1], data={"template_id": "python-backend", "hours_per_week": "0"}, headers=HTMX
    )

    assert response.status_code == 422
    assert response.text.lstrip().startswith('<section id="goal-panel"')
    assert "Hours per week must be a whole number from 1 to 60." in response.text


def test_a_goal_template_says_the_ai_is_reading_the_goal_while_it_runs(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    templates = opening_tags(page, 'name="template_id"')
    assert len(templates) == 6
    assert {busy_text(page, button) for button in templates} == {"AI is reading your goal…"}


def test_the_free_text_goal_button_follows_the_goal_type_rendered_by_default(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    button = free_text_button(page)
    label = page[page.index(button) + len(button) :].split("</button>")[0]
    assert label.strip() == "Find the skills for this role"
    assert busy_text(page, button) == "AI is reading your role…"


@pytest.mark.parametrize("goal_type", ["project", "new stack"])
def test_the_free_text_goal_button_follows_the_goal_type_given_back(
    client: TestClient, goal_type: str
) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions",
        data={"goal_text": "", "goal_type": goal_type},  # refused: the goal step comes back
        headers=HTMX,
    ).text

    word = GOAL_BUSY_TEXTS[goal_type]
    button = free_text_button(page)
    label = page[page.index(button) + len(button) :].split("</button>")[0]
    assert label.strip() == f"Find the skills for this {word}"
    assert busy_text(page, button) == f"AI is reading your {word}…"


def test_each_goal_type_carries_the_label_and_busy_text_the_script_swaps_in(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    options = re.findall(
        r'<option value="([^"]+)"[^>]*data-goal-label="([^"]+)"'
        r'[^>]*data-goal-busy="([^"]+)"',
        page,
    )
    assert options == [
        (goal_type, f"Find the skills for this {word}", f"AI is reading your {word}…")
        for goal_type, word in GOAL_BUSY_TEXTS.items()
    ]
    goal_script(client, page)


def test_build_my_roadmap_disables_itself_and_says_it_is_building_the_roadmap(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions", data={"template_id": "python-backend"}, headers=HTMX
    ).text

    (form,) = opening_tags(page, 'hx-post="/roadmaps"')
    assert 'hx-sync="this:drop"' in form
    assert 'hx-disabled-elt="find button"' in form
    assert busy_text(page, form) == "Building your roadmap…"


def form_fields(form: str) -> dict[str, str]:
    """The hidden fields of `form`, as a browser without JavaScript sends them."""
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))


@pytest.mark.parametrize(
    "goal", [NO_JS_GOAL, {"template_id": "python-backend"}], ids=["free-text", "template"]
)
def test_without_js_the_goal_form_and_its_questions_post_full_pages(
    client: CsrfTestClient, goal: dict[str, str]
) -> None:
    create_developer(client)
    page = client.get("/profile").text
    goal_form = re.search(
        r'<form method="post" action="(/roadmaps/questions)".*?</form>', page, re.S
    )
    assert goal_form is not None
    client.send_token = False  # the browser sends only the form's own fields

    questions = client.post(
        goal_form[1], data={**form_fields(goal_form[0]), **goal, "hours_per_week": "6"}
    ).text
    assert "<html" in questions and "Build my roadmap" in questions
    form = re.search(
        r'<form method="post" action="(/roadmaps(?:/free-text)?)".*?</form>', questions, re.S
    )
    assert form is not None
    response = client.post(form[1], data={**form_fields(form[0]), "hours_per_week": "6"})

    assert response.status_code == 200  # the redirect to the roadmap, followed
    assert "<html" in response.text and "data-step" in response.text


# --- The roadmap page: summary first, gap before path (#192) --------------------------------


def element_at(page: str, element_id: str) -> int:
    """Where the element with this id opens in `page`."""
    found = re.search(rf'<[a-z]+ [^>]*\bid="{element_id}"', page)
    assert found, f"no element with id {element_id}"
    return found.start()


def jump_links(page: str) -> list[tuple[str, str]]:
    """The page's jump links: (target id, text)."""
    start = element_at(page, "jump-links")
    nav = page[start : page.index("</nav>", start)]
    return re.findall(r'href="#([a-z-]+)"[^>]*>([^<]+)<', nav)


def test_the_roadmap_page_shows_summary_links_changes_gap_path_market_then_history(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX)  # version 2

    page = client.get(roadmap).text

    order = [
        "roadmap-summary",
        "jump-links",
        "what-changed",
        "gap",
        "path",
        "market",
        "target-companies",
        "version-history",
    ]
    places = [element_at(page, element_id) for element_id in order]
    assert places == sorted(places)
    links = jump_links(page)
    assert [text for _, text in links] == ["Gap", "Path", "Market", "History"]
    for target, _ in links:
        element_at(page, target)  # each link lands on an element of the page


# --- The questions page asks for a target domain only where it counts (#191) ------------


@pytest.mark.parametrize(
    ("goal_type", "asked"), [("role", True), ("project", False), ("new stack", True)]
)
def test_the_questions_page_asks_a_target_domain_for_a_role_or_a_new_stack_only(
    client: TestClient, goal_type: str, asked: bool
) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions",
        data={"goal_text": "Ship a payments service", "goal_type": goal_type},
        headers=HTMX,
    ).text

    assert "Build my roadmap" in page
    assert ('name="target_domain"' in page) is asked


def test_for_a_new_stack_the_target_domain_is_marked_for_a_job_and_visible_without_js(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.post(
        "/roadmaps/questions",
        data={"goal_text": "Learn Go", "goal_type": "new stack"},
        headers=HTMX,
    ).text

    (field,) = opening_tags(page, "data-for-a-job")
    assert "hidden" not in field  # the script hides it for "to build something"
    assert 'name="target_domain"' in page[page.index(field) :]


# --- "It is a" shows once a goal is typed (#191) ------------------------------------------


def goal_script(client: TestClient, page: str) -> str:
    """The goal form script the page loads."""
    script = re.search(r'<script src="([^"]*goal-form[^"]*)"', page)
    assert script is not None
    response = client.get(script.group(1))
    assert response.status_code == 200
    return response.text


def test_it_is_a_is_rendered_visible_and_the_script_hides_it_until_a_goal_is_typed(
    client: TestClient,
) -> None:
    create_developer(client)

    page = client.get("/profile").text

    (field,) = opening_tags(page, "data-goal-type-field")
    assert "It is a" in page[page.index(field) :].split("</label>")[0]
    assert "hidden" not in field  # without JavaScript it stays visible
    (textarea,) = opening_tags(page, 'name="goal_text"')
    assert "data-goal-text" in textarea
    script = goal_script(client, page)
    assert "[data-goal-type-field]" in script and "[data-goal-text]" in script
    assert "[data-for-a-job]" in script
