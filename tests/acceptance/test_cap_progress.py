"""Capability 4 — progress check, through the HTTP seam (TestClient + temporary SQLite)."""

import asyncio
import re
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from html.parser import HTMLParser
from typing import Any, cast

import httpx2  # the HTTP client TestClient is built on
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models import LanguageModelInput
from langchain_core.runnables import Runnable, RunnableLambda
from sqlalchemy import Connection, event, text
from sqlmodel import Session, select

from app.csrf import HEADER_NAME
from app.domain import gap
from app.domain.evidence import MAX_AI_USE, ReviewAnswer, Verdict
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph
from app.models import Developer, EvidenceSubmission, GapAdjustment, Roadmap
from app.roadmaps import Roadmaps
from tests.acceptance.test_cap_gap import PYTHON, rows
from tests.acceptance.test_cap_path import (
    API,
    DOCKER,
    FASTAPI,
    GIT,
    HTMX,
    STILL_NEEDED,
    V1,
    V1_ROWS,
    diff,
    header,
    open_python_backend,
    path_version,
    refresh_market,
    rows_without_skill,
    search_posts,
    stored_versions,
)
from tests.acceptance.test_cap_profile import (
    add_graph_skill,
    create_developer,
    profile_row,
    profile_skill_id,
)
from tests.conftest import (
    LOCAL_URL,
    CsrfTestClient,
    FakeChatModel,
    busy_text,
    opening_tags,
    use_chat_models,
)


def completion_url(page: str, position: int) -> str:
    """The URL that self-reports the step at `position` as done."""
    match = re.search(rf'hx-post="([^"]+)" data-completes="{position}"', page)
    assert match, f"no completion button for step {position}"
    return match.group(1)


def complete(client: TestClient, page: str, position: int) -> httpx2.Response:
    return client.post(completion_url(page, position), headers=HTMX)


def test_completing_the_next_step_marks_it_raises_the_profile_and_moves_next(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    response = complete(client, page, 1)  # Git: Beginner → Intermediate

    assert response.status_code == 200
    assert "<html" not in response.text  # an HTMX partial
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "done_self_reported"
    assert steps[GIT]["next"] == "false"
    assert steps[API]["next"] == "true"
    assert "self-reported" in response.text
    (progress,) = rows_without_skill(response.text, "data-progress")
    assert progress == {"done": "1", "total": "7"}
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Intermediate"' in git
    assert 'data-years="1"' in git  # years are not changed


def test_a_skill_missing_from_the_profile_is_added_at_the_target_level(
    client: TestClient,
) -> None:
    page = complete(client, client.get(open_python_backend(client)).text, 1).text

    complete(client, page, 2)  # API: missing → Beginner (implied by REST API)

    api = profile_row(client.get("/profile").text, f'data-skill-id="{API}"')
    for shown in ('data-level="Beginner"', 'data-years="0"', 'data-source="progress"'):
        assert shown in api


def test_a_higher_level_already_in_the_profile_is_kept(client: TestClient) -> None:
    page = complete(client, client.get(open_python_backend(client)).text, 1).text
    add_graph_skill(client, API, "Expert", "6")  # raised by hand after the path was made

    complete(client, page, 2)  # API: target Beginner

    api = profile_row(client.get("/profile").text, f'data-skill-id="{API}"')
    for shown in ('data-level="Expert"', 'data-years="6"', 'data-source="manual"'):
        assert shown in api


def test_completing_a_step_re_plans_into_one_new_version_that_names_it_completed(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    page = complete(client, client.get(roadmap).text, 1).text

    assert stored_versions(client, roadmap) == [V1, V1]
    assert path_version(page) == "2"
    assert diff(page) == {GIT: ("kept", "completed"), **dict.fromkeys(V1_ROWS[1:], STILL_NEEDED)}
    assert list(rows(page, "data-next-step")) == [API]  # in the "What changed" panel


STALE = "That step is from an earlier version of your path"


def test_a_step_of_an_earlier_version_cannot_be_completed_and_the_latest_is_shown(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)  # version 2

    again = complete(client, page, 2)  # from the version 1 page

    assert again.status_code == 409
    assert STALE in again.text
    assert path_version(again.text) == "2"
    (progress,) = rows_without_skill(again.text, "data-progress")
    assert progress == {"done": "1", "total": "7"}
    assert f'data-skill-id="{API}"' not in client.get("/profile").text  # not raised


def test_completing_a_done_step_again_leaves_the_profile_alone(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)
    add_graph_skill(client, GIT, "Beginner", "1")  # lowered by hand after completing

    response = complete(client, page, 1)

    assert response.status_code == 409
    assert "That step is already done." in response.text
    assert STALE not in response.text
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git


def test_a_developer_cannot_complete_a_step_of_another_developers_roadmap(
    client: TestClient,
) -> None:
    url = completion_url(client.get(open_python_backend(client)).text, 1)
    create_developer(client, "Bo Example", "bo@example.com")

    response = client.post(url, headers=HTMX)

    assert response.status_code == 404
    assert "No such roadmap" in response.text


def test_an_unknown_step_of_the_developers_roadmap_returns_404(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    response = client.post(f"{roadmap}/steps/999/completion", headers=HTMX)

    assert response.status_code == 404


def test_progress_counts_up_to_roadmap_complete_with_no_next_step(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    assert "Roadmap complete" not in page

    for done in range(1, 8):
        page = complete(client, page, done).text
        (progress,) = rows_without_skill(page, "data-progress")
        assert progress == {"done": str(done), "total": "7"}
        steps = rows(page, "data-step")
        assert [step["status"] for step in steps.values()].count("pending") == 7 - done
        if done < 7:
            assert list(steps.values())[done]["next"] == "true"  # the first not done

    assert "Roadmap complete" in page
    assert all(step["next"] == "false" for step in rows(page, "data-step").values())
    assert "data-completes" not in page
    assert "Roadmap complete" in client.get(roadmap).text


def test_a_page_view_racing_a_completion_does_not_undo_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    roadmap_url = open_python_backend(client)
    page = client.get(roadmap_url).text
    app = cast(FastAPI, client.app)
    graph = app.state.skill_graph

    with Session(app.state.engine) as view:  # a page view, in its own session
        roadmap = view.get(Roadmap, int(roadmap_url.rsplit("/", 1)[1]))
        assert roadmap is not None
        developer = view.get(Developer, roadmap.developer_id)
        assert developer is not None
        roadmaps = Roadmaps(view, graph, developer)
        gap = roadmaps.gap(roadmap)
        # The view re-plans version 1 (a change it saw: Docker left out) into version 2 …
        stale = replace(gap, items=gap.items[:-1], excluded=(DOCKER,))
        monkeypatch.setattr(roadmaps, "gap", lambda _: stale)

        @event.listens_for(view, "before_flush", once=True)
        def complete_meanwhile(*_: object) -> None:  # … while Git is completed first
            complete(client, page, 1)

        version = roadmaps.current_path(roadmap)

        assert version.number == 2
        assert version.steps[0].status == "done_self_reported"

    assert stored_versions(client, roadmap_url) == [V1, V1]
    assert rows(client.get(roadmap_url).text, "data-step")[GIT]["status"] == "done_self_reported"


type Write = Callable[[Session, SkillGraph, Roadmap, Developer], object]


def complete_while_another_write_lands_first(
    client: TestClient, page: str, position: int, write: Write
) -> httpx2.Response:
    """Complete the step at `position` of `page`'s version, while `write` commits in its
    own session after the completion's checks and before its first write, as a
    concurrent request finishing in between would."""
    app = cast(FastAPI, client.app)
    roadmap_id = int(completion_url(page, position).split("/")[2])

    def other_request(*_: object) -> None:
        with Session(app.state.engine) as other:
            roadmap = other.get(Roadmap, roadmap_id)
            assert roadmap is not None
            developer = other.get(Developer, roadmap.developer_id)
            assert developer is not None
            write(other, app.state.skill_graph, roadmap, developer)

    event.listen(Session, "before_flush", other_request, once=True)
    try:
        return complete(client, page, position)
    finally:
        event.remove(Session, "before_flush", other_request)


def exclude_git(session: Session, graph: SkillGraph, roadmap: Roadmap, developer: Developer):
    """A gap change re-planned into version 2: Git leaves, so every step moves up."""
    assert roadmap.id is not None
    session.add(GapAdjustment.storing(roadmap.id, gap.GapAdjustment.exclude(GIT)))
    session.commit()
    return Roadmaps(session, graph, developer).current_path(roadmap)


def complete_api(session: Session, graph: SkillGraph, roadmap: Roadmap, developer: Developer):
    """Another completion of API (step 2), stored as version 2 with API moved first."""
    roadmaps = Roadmaps(session, graph, developer)
    version_1 = roadmaps.latest_version(roadmap)
    assert version_1 is not None
    api = next(step for step in version_1.steps if step.position == 2)
    assert api.skill == API
    return roadmaps.complete(api, StepStatus.DONE_SELF_REPORTED)


@pytest.mark.parametrize("other_write", [exclude_git, complete_api])
def test_a_completion_checked_against_a_replaced_version_is_refused(
    client: TestClient, other_write: Write
) -> None:
    roadmap_url = open_python_backend(client)
    page = client.get(roadmap_url).text

    response = complete_while_another_write_lands_first(client, page, 2, other_write)  # API

    assert response.status_code == 409
    assert path_version(response.text) == "2"
    steps = rows(response.text, "data-step")
    if GIT in steps:
        assert steps[GIT]["status"] == "pending"  # not completed by position
    assert len(stored_versions(client, roadmap_url)) == 2
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git


# A completion of Git raises its row in the profile. SQLite locks the whole database for any
# write, Postgres only the rows written: these are the ones the completion needs.
LOCK_THE_PROFILE = text("UPDATE profileskill SET years = years")


def test_a_completion_waits_for_a_simultaneous_write_instead_of_failing(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    engine = cast(FastAPI, client.app).state.engine

    released = threading.Event()

    def release(other: Connection) -> None:
        released.set()  # before the commit: the completion can only follow it
        other.commit()

    with engine.connect() as other:  # another request is writing, and holds the lock
        other.execute(LOCK_THE_PROFILE)
        finish = threading.Timer(0.3, release, args=(other,))
        finish.start()
        try:
            response = complete(client, page, 1)
            waited = released.is_set()
        finally:
            finish.join()

    assert waited
    assert response.status_code == 200
    assert rows(response.text, "data-step")[GIT]["status"] == "done_self_reported"


HELD = 5.0  # how long the lock is held at most: well inside the busy timeout (15 s)


def test_a_request_waiting_for_the_write_lock_does_not_hold_up_the_others(
    client: CsrfTestClient,
) -> None:
    """The lock is released only once the picker is served (or after `HELD`, if it never
    is): the outcome, not the clock, shows that the picker did not wait (#221)."""
    page = client.get(open_python_backend(client)).text
    app = cast(FastAPI, client.app)
    served, released = threading.Event(), threading.Event()
    token_header = {HEADER_NAME: client.page_token()}  # this request skips the test client

    async def complete_and_meanwhile_open_the_picker() -> tuple[bool, int, bool, httpx2.Response]:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=LOCAL_URL, cookies=dict(client.cookies)
        ) as http:
            completion = asyncio.create_task(
                http.post(completion_url(page, 1), headers=HTMX | token_header)
            )
            await asyncio.sleep(0.2)  # the completion is now waiting for the lock
            picker = await http.get("/")
            released_first = released.is_set()  # read before the release can start
            still_waiting = not completion.done()
            served.set()
            return released_first, picker.status_code, still_waiting, await completion

    def release(other: Connection) -> None:
        served.wait(HELD)  # a picker stuck behind the completion is never served
        other.commit()
        released.set()

    with app.state.engine.connect() as other:  # another request is writing, and holds the lock
        other.execute(LOCK_THE_PROFILE)
        finish = threading.Thread(target=release, args=(other,))
        finish.start()
        try:
            released_first, picker_status, still_waiting, completion = asyncio.run(
                complete_and_meanwhile_open_the_picker()
            )
        finally:
            finish.join()

    assert picker_status == 303  # served (to the profile) …
    assert not released_first  # … before the lock was released …
    assert still_waiting  # … while the completion still waited for it
    assert completion.status_code == 200
    assert rows(completion.text, "data-step")[GIT]["status"] == "done_self_reported"


def test_when_the_path_changes_each_change_is_a_new_version_with_its_reason(
    client: TestClient,
) -> None:
    create_developer(client)
    fastapi_row = profile_skill_id(
        add_graph_skill(client, FASTAPI, "Beginner", "1").text, f'data-skill-id="{FASTAPI}"'
    )
    opened = client.post("/roadmaps", data={"template_id": "python-backend"})
    roadmap, page = opened.url.path, opened.text
    first = list(rows(page, "data-step"))
    assert path_version(page) == "1"
    assert DOCKER in first
    assert rows(page, "data-step")[FASTAPI]["current"] == "Beginner"

    # 1. Complete step 1: kept as done, named "completed"; the next step moves on.
    page = complete(client, page, 1).text
    assert path_version(page) == "2"
    assert diff(page)[first[0]] == ("kept", "completed")
    assert list(rows(page, "data-next-step")) == [first[1]]

    # 2. Exclude Docker: dropped, "excluded by you"; step 1 stays done.
    page = client.post(f"{roadmap}/exclusions", data={"skill_id": DOCKER}, headers=HTMX).text
    assert path_version(page) == "3"
    assert diff(page)[DOCKER] == ("dropped", "excluded by you")
    assert diff(page)[first[0]] == ("kept", "completed")

    # 3. Raise FastAPI to its target in the profile: dropped with that reason.
    client.put(
        f"/profile/skills/{fastapi_row}",
        data={"level": "Intermediate", "years": "1"},
        headers=HTMX,
    )
    page = client.get(roadmap).text
    assert path_version(page) == "4"
    assert diff(page)[FASTAPI] == ("dropped", "already at target level in your profile")

    steps = rows(page, "data-step")
    assert list(steps) == [s for s in first if s not in (DOCKER, FASTAPI)]
    assert steps[first[0]]["status"] == "done_self_reported"
    assert steps[first[1]]["next"] == "true"  # the first step not done
    assert list(rows(page, "data-next-step")) == [first[1]]
    assert len(stored_versions(client, roadmap)) == 4

    # Earlier versions keep their own steps and statuses.
    version_1 = rows(client.get(f"{roadmap}/versions/1").text, "data-step")
    assert list(version_1) == first
    assert version_1[first[0]]["status"] == "pending"
    version_2 = rows(client.get(f"{roadmap}/versions/2").text, "data-step")
    assert version_2[first[0]]["status"] == "done_self_reported"
    assert DOCKER in version_2


def test_progress_in_one_roadmap_shrinks_the_gap_of_a_new_one_and_leaves_it_unchanged(
    client: TestClient,
) -> None:
    roadmap_a = open_python_backend(client)  # Python backend: FastAPI to Intermediate
    complete(client, client.get(roadmap_a).text, 4)  # FastAPI done
    a_before = client.get(roadmap_a).text
    a_versions = stored_versions(client, roadmap_a)

    b = client.post("/roadmaps", data={"template_id": "ai-engineer"})

    roadmap_b = b.url.path
    assert roadmap_b != roadmap_a
    b_steps = rows(b.text, "data-step")
    assert b_steps  # AI engineer still has skills to learn
    assert FASTAPI not in b_steps  # Beginner wanted, Intermediate in the profile
    assert PYTHON not in b_steps  # Advanced in the profile
    assert {FASTAPI, PYTHON} <= set(rows(b.text, "data-covered-item"))

    a_after = client.post(f"{roadmap_a}/activation")

    assert a_after.url.path == roadmap_a
    assert rows(a_after.text, "data-step") == rows(a_before, "data-step")
    assert rows(a_after.text, "data-step")[FASTAPI]["status"] == "done_self_reported"
    assert stored_versions(client, roadmap_a) == a_versions  # no re-plan on the way back


# Evidence: the developer submits a written answer (and optionally a public link) for a
# step's checkpoint, and the review decides whether the step is done.

EVIDENCE = "I built a small FastAPI service and wrote tests for each endpoint."


def evidence_url(page: str, position: int) -> str:
    """The URL that submits evidence for the step at `position`."""
    match = re.search(rf'hx-post="([^"]+)" data-evidence-for="{position}"', page)
    assert match, f"no evidence form for step {position}"
    return match.group(1)


def submit_evidence(
    client: TestClient,
    page: str,
    position: int,
    text: str = EVIDENCE,
    link: str = "",
    ai_use: str = "",
) -> httpx2.Response:
    return client.post(
        evidence_url(page, position),
        data={"text": text, "link": link, "ai_use": ai_use},
        headers=HTMX,
    )


@pytest.mark.parametrize(
    ("text", "link", "error"),
    [
        ("Too short.", "", "Write 20 to 10,000 characters"),
        ("x" * 10_001, "", "Write 20 to 10,000 characters"),
        ("   " + "x" * 19 + "   ", "", "Write 20 to 10,000 characters"),  # spaces don't count
        (EVIDENCE, "ftp://example.com/repo", "The link must start with http:// or https://"),
        (EVIDENCE, "javascript:alert(1)", "The link must start with http:// or https://"),
        (EVIDENCE, "not a link", "The link must start with http:// or https://"),
        (f"{EVIDENCE}\x00", "", "Write 20 to 10,000 characters"),  # Postgres stores no NUL
        (EVIDENCE, "https://example.com/\x00", "The link must start with http:// or https://"),
    ],
)
def test_invalid_evidence_re_renders_the_step_with_the_error(
    client: TestClient, text: str, link: str, error: str
) -> None:
    page = client.get(open_python_backend(client)).text
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE))
    use_chat_models(client, model)

    response = submit_evidence(client, page, 1, text, link)

    assert response.status_code == 422
    assert model.received == []  # refused before the paid review
    (shown,) = rows_without_skill(response.text, "data-evidence-error")
    assert shown == {"evidence-error": str(1)}
    assert error in response.text
    assert rows(response.text, "data-step")[GIT]["status"] == "pending"
    assert "data-evidence-attempt" not in response.text


def test_a_nul_in_how_ai_was_used_is_refused_before_the_review(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE))
    use_chat_models(client, model)

    response = submit_evidence(client, page, 1, ai_use="It wrote\x00 the tests")

    assert response.status_code == 422
    assert "Write at most 2,000 characters about how you used AI" in response.text
    assert model.received == []


HINT = "Add a test for the 404 path of your GET endpoint, then submit again."


def attempts(page: str) -> list[dict[str, str]]:
    """The listed evidence attempts, newest first."""
    return rows_without_skill(page, "data-evidence-attempt")


def test_a_not_yet_review_keeps_the_step_pending_shows_the_hint_and_lists_the_attempt(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)))

    response = submit_evidence(client, page, 1)

    assert response.status_code == 200
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "pending"
    assert steps[GIT]["next"] == "true"
    assert HINT in response.text
    assert attempts(response.text) == [
        {"evidence-attempt": "1", "verdict": "not_yet", "ai": "true", "link-read": "none"}
    ]
    assert EVIDENCE in response.text  # the attempt shows what was submitted
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git

    again = submit_evidence(client, client.get(roadmap).text, 1)

    assert [attempt["evidence-attempt"] for attempt in attempts(again.text)] == ["2", "1"]


def test_a_done_review_completes_the_step_raises_the_level_and_moves_next(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    assert path_version(page) == "1"
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))

    response = submit_evidence(client, page, 1)  # Git: Beginner → Intermediate

    assert response.status_code == 200
    assert path_version(response.text) == "2"
    assert diff(response.text)[GIT] == ("kept", "completed")
    steps = rows(response.text, "data-step")
    assert steps[GIT]["status"] == "done"  # reviewed, not self-reported
    assert steps[GIT]["next"] == "false"
    assert steps[API]["next"] == "true"
    assert "Done · self-reported" not in response.text
    assert attempts(response.text) == [
        {"evidence-attempt": "1", "verdict": "done", "ai": "true", "link-read": "none"}
    ]
    (progress,) = rows_without_skill(response.text, "data-progress")
    assert progress == {"done": "1", "total": "7"}
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Intermediate"' in git


def step_badges(page: str) -> list[str]:
    """The status badge each step of a version page shows, in step order."""
    return [
        re.sub(r"\s+", " ", badge).strip()
        for step in re.findall(r"<li data-step.*?</li>", page, re.DOTALL)
        for badge in re.findall(r"<small[^>]*>(.*?)</small>", step, re.DOTALL)
    ]


def test_a_version_page_shows_each_step_status_as_of_that_version(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))
    page = submit_evidence(client, client.get(roadmap).text, 1).text  # Git, reviewed: v2
    complete(client, page, 2)  # the API step, self-reported: v3

    version_1 = step_badges(client.get(f"{roadmap}/versions/1").text)
    version_3 = step_badges(client.get(f"{roadmap}/versions/3").text)

    assert version_1 == ["To do"] * 7
    assert version_3 == ["Done", "Done · self-reported"] + ["To do"] * 5


def test_evidence_for_a_step_that_is_done_already_is_refused_without_a_review(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)  # version 2
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT))
    use_chat_models(client, model)

    response = submit_evidence(client, page, 1)  # from the version 1 page

    assert response.status_code == 409
    assert "That step is already done." in response.text
    assert rows(response.text, "data-step")[GIT]["status"] == "done_self_reported"
    assert attempts(response.text) == []
    assert model.received == []


def test_evidence_for_a_step_of_an_earlier_version_is_refused_without_a_review(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    complete(client, page, 1)  # version 2
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE))
    use_chat_models(client, model)

    response = submit_evidence(client, page, 2)  # API, from the version 1 page

    assert response.status_code == 409
    assert STALE in response.text
    assert path_version(response.text) == "2"
    assert rows(response.text, "data-step")[API]["status"] == "pending"
    assert attempts(response.text) == []
    assert model.received == []


class ReviewWhileAnotherWriteLands(FakeChatModel):
    """Answers like FakeChatModel, after `meanwhile` ran: a concurrent request finishing
    while the review is under way."""

    meanwhile: Callable[[], object] = lambda: None

    def with_structured_output(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, schema: Any, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        answer = super().with_structured_output(schema, **kwargs)

        def respond(prompt: LanguageModelInput) -> Any:
            self.meanwhile()
            return answer.invoke(prompt)

        return RunnableLambda(respond)


def test_a_done_review_whose_step_was_replaced_meanwhile_keeps_the_attempt_and_answers_409(
    client: TestClient,
) -> None:
    roadmap_url = open_python_backend(client)
    page = client.get(roadmap_url).text
    app = cast(FastAPI, client.app)

    def api_completed_elsewhere() -> None:
        with Session(app.state.engine) as other:
            roadmap = other.get(Roadmap, int(roadmap_url.rsplit("/", 1)[1]))
            assert roadmap is not None
            developer = other.get(Developer, roadmap.developer_id)
            assert developer is not None
            complete_api(other, app.state.skill_graph, roadmap, developer)  # version 2

    model = ReviewWhileAnotherWriteLands(
        answer=ReviewAnswer(verdict=Verdict.DONE), meanwhile=api_completed_elsewhere
    )
    use_chat_models(client, model)

    response = submit_evidence(client, page, 1)  # Git, checked against version 1

    assert response.status_code == 409
    assert STALE in response.text
    assert path_version(response.text) == "2"
    assert rows(response.text, "data-step")[GIT]["status"] == "pending"
    assert attempts(response.text) == [  # the review happened, so the attempt is kept
        {"evidence-attempt": "1", "verdict": "done", "ai": "true", "link-read": "none"}
    ]
    git = profile_row(client.get("/profile").text, f'data-skill-id="{GIT}"')
    assert 'data-level="Beginner"' in git


def test_reviewing_evidence_updates_the_header_in_place(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 1)  # no AI: the fallback review

    assert 'hx-swap-oob="true"' in response.text
    assert header(response.text)["goal"] == "Python backend"


# One request at a time (#46): a double click sends one request, not a second that answers 409.


def test_every_completion_button_disables_itself_and_drops_a_second_request(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    buttons = opening_tags(page, "data-completes")

    assert len(buttons) > 1
    for button in buttons:
        assert 'hx-disabled-elt="this"' in button
        assert "hx-sync=" in button and ":drop" in button


def test_evidence_and_completion_of_a_step_drop_each_other_while_one_runs(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    forms = opening_tags(page, "data-evidence-for")
    buttons = opening_tags(page, "data-completes")

    assert len(forms) == len(buttons) > 1
    for form, button in zip(forms, buttons, strict=True):
        assert 'hx-sync="this:drop"' in form
        assert 'hx-disabled-elt="find button"' in form
        assert 'hx-sync="closest form:drop"' in button


def test_submitting_evidence_says_the_ai_is_reviewing_it_and_self_reporting_does_not(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    forms = opening_tags(page, "data-evidence-for")
    buttons = opening_tags(page, "data-completes")

    assert len(forms) == len(buttons) > 1
    for form, button in zip(forms, buttons, strict=True):
        assert 'hx-indicator="find [data-busy]"' in form
        assert busy_text(page, form) == "AI is reviewing your evidence…"
        assert 'hx-indicator="this"' in button  # not the review's text


def test_without_js_the_evidence_form_posts_a_full_page_with_the_review(
    client: CsrfTestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))
    form = re.search(
        r'<form method="post" action="([^"]+)"[^>]*data-evidence-for="1".*?</form>', page, re.S
    )
    assert form is not None
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form[0]))
    client.send_token = False  # the browser sends only the form's own fields

    response = client.post(form[1], data={**fields, "text": EVIDENCE})

    assert response.status_code == 200, response.text
    assert "<html" in response.text
    assert rows(response.text, "data-step")[GIT]["status"] == "done"


class FormButtons(HTMLParser):
    """The `data-completes` buttons met inside each step's evidence form, by position."""

    def __init__(self) -> None:
        super().__init__()
        self.form: str | None = None
        self.inside: dict[str, list[str]] = {}
        self.all_completes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "form" and "data-evidence-for" in found:
            self.form = found["data-evidence-for"] or ""
            self.inside[self.form] = []
        elif "data-completes" in found:
            self.all_completes.append(found["data-completes"] or "")
            if self.form is not None:
                self.inside[self.form].append(found["data-completes"] or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self.form = None


def test_each_completion_button_sits_inside_its_own_steps_evidence_form(
    client: TestClient,
) -> None:
    parser = FormButtons()
    parser.feed(client.get(open_python_backend(client)).text)

    assert len(parser.all_completes) > 1
    assert parser.inside == {position: [position] for position in parser.all_completes}


AI_USE = "I asked the assistant for a first draft, then rewrote the error handling myself."
AI_QUESTION = "How did you use AI, and what did you change?"


def stored_ai_use(client: TestClient) -> list[str | None]:
    with Session(cast(FastAPI, client.app).state.engine) as session:
        return [attempt.ai_use for attempt in session.exec(select(EvidenceSubmission))]


def test_every_evidence_form_asks_how_the_developer_used_ai(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    assert page.count(AI_QUESTION) == 7  # one per step
    assert page.count('name="ai_use"') == 7
    assert page.count(f'maxlength="{MAX_AI_USE}"') >= 7  # the limit the server enforces


def test_the_answer_about_ai_use_is_stored_with_the_evidence(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 1, ai_use=f"  {AI_USE}  ")

    assert response.status_code == 200
    assert stored_ai_use(client) == [AI_USE]


def test_the_ai_use_answer_is_optional(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    submit_evidence(client, page, 1, ai_use="   ")

    assert stored_ai_use(client) == [None]


def test_a_too_long_ai_use_answer_re_renders_the_step_with_the_error_and_stores_nothing(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 1, ai_use="x" * 2_001)

    assert response.status_code == 422
    assert "Write at most 2,000 characters about how you used AI." in response.text
    assert stored_ai_use(client) == []


# --- Half-typed evidence survives the market answer's swap (#152, D37) ----------------------


def preserved_fields_by_skill(markup: str) -> dict[str, dict[str, str]]:
    """Each pending step's evidence fields (name -> id), by skill (graph id or custom name)."""
    found: dict[str, dict[str, str]] = {}
    for chunk in re.split(r"(?=<li [^>]*\bdata-step\b)", markup)[1:]:
        skill = re.search(r'data-(?:skill-id|custom-skill)="([^"]+)"', chunk)
        assert skill
        fields = {}
        for tag in re.findall(r"<(?:textarea|input)\b[^>]*>", chunk):
            name = re.search(r'\bname="(text|link|ai_use)"', tag)
            if name:
                assert "hx-preserve" in tag, f"{name[1]} is not preserved"
                fields[name[1]] = re.search(r'\bid="([^"]+)"', tag)[1]  # type: ignore[index]
        if fields:
            found[skill[1]] = fields
    return found


def test_the_market_answer_keeps_each_steps_evidence_fields_keyed_by_its_skill(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    before = preserved_fields_by_skill(client.get(path).text)
    search_posts(client)  # a re-plan: Docker first, a new path version with new step ids

    answer = refresh_market(client, path).text

    after = preserved_fields_by_skill(answer)
    assert set(after) == set(before) and len(after) > 1
    for skill, fields in after.items():
        assert set(fields) == {"text", "link", "ai_use"}
        assert fields == before[skill]  # the same ids, whatever the step's new position
    ids = [i for fields in after.values() for i in fields.values()]
    assert len(set(ids)) == len(ids)


def test_the_market_replan_reorders_the_steps_but_each_field_stays_with_its_own_skill(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client)
    before = preserved_fields_by_skill(client.get(path).text)
    search_posts(client)

    refresh_market(client, path)

    after = preserved_fields_by_skill(client.get(path).text)  # the page a reload shows
    assert list(after) != list(before)  # Docker moved up: the order really changed
    assert after == before


def field_tags(markup: str, position: int) -> list[str]:
    """The evidence field tags of the pending step at `position`."""
    (chunk,) = [
        c
        for c in re.split(r"(?=<li [^>]*\bdata-step\b)", markup)
        if f'data-position="{position}"' in c
    ]
    return [t for t in re.findall(r"<(?:textarea|input)\b[^>]*>", chunk) if "evidence-" in t]


def test_a_custom_skills_step_keys_its_evidence_fields_by_the_custom_skill_id(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    tags = field_tags(page, 7)  # AI-assisted coding, the baseline: a custom skill

    assert len(tags) == 3
    assert all(re.search(r'id="evidence-[a-z-]+-c\d+"', tag) for tag in tags)


def test_a_stored_attempt_comes_back_with_empty_unpreserved_fields_for_its_step_only(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)))

    response = submit_evidence(client, page, 1)

    assert response.status_code == 200
    assert "data-evidence-attempt" in response.text
    mine = field_tags(response.text, 1)
    assert len(mine) == 3 and not any("hx-preserve" in tag for tag in mine)
    for position in (2, 3):
        assert all("hx-preserve" in tag for tag in field_tags(response.text, position))


def test_a_refused_submission_keeps_the_typed_fields_preserved(client: TestClient) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 1, EVIDENCE, "not a link")

    assert response.status_code == 422
    assert all("hx-preserve" in tag for tag in field_tags(response.text, 1))


# --- The roadmap summary follows progress (#192) --------------------------------------------


def summary(page: str) -> dict[str, str]:
    """The summary's progress, next step and deadline status."""
    (progress,) = rows_without_skill(page, "data-summary-progress")
    (upcoming,) = rows_without_skill(page, "data-summary-next")
    (deadline,) = rows_without_skill(page, "data-summary-deadline")
    return {
        "progress": f"{progress['done']} / {progress['total']}",
        "next": upcoming["summary-next"],
        "deadline": deadline["summary-deadline"],
    }


def test_the_summary_shows_progress_the_linked_next_step_and_the_deadline_status(
    client: TestClient, today: date
) -> None:
    path = open_python_backend(client, target_date=date(today.year + 2, 1, 1).isoformat())
    page = client.get(path).text
    assert summary(page) == {"progress": "0 / 7", "next": "Git", "deadline": "on-track"}
    assert 'href="#next-step" data-summary-next="Git"' in page

    response = complete(client, page, 1).text  # an HTMX answer: the summary comes with it

    assert summary(response) == {"progress": "1 / 7", "next": "API", "deadline": "on-track"}
    assert "my-roadmaps" not in client.get(path).text  # no second, stale progress (#192)


# --- Only the next step is open (#192) -------------------------------------------------------


def step_cards(page: str) -> dict[str, str]:
    """Each step's markup, by position."""
    chunks = re.split(
        r"(?=<li [^>]*\bdata-step\b)", page[: page.index("</ol>", page.index('id="step-list"'))]
    )
    found = {}
    for chunk in chunks[1:]:
        position = re.search(r'data-position="(\d+)"', chunk)
        assert position
        found[position[1]] = chunk
    return found


def folded_line(card: str) -> str | None:
    """The one-line summary of a folded (closed) step, or None for an open card."""
    if "<details" not in card:
        return None
    assert re.search(r"<details(?![^>]*\bopen\b)", card), "a folded step starts closed"
    line = re.search(r"<summary[^>]*>(.*?)</summary>", card, re.S)
    assert line
    shown = re.sub(r'<span [^>]*aria-hidden="true"[^>]*>.*?</span>', " ", line[1])  # the chevron
    return " ".join(re.sub(r"<[^>]+>", " ", shown).split())


def test_only_the_next_step_is_open_the_others_fold_to_a_one_line_summary(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    page = complete(client, client.get(roadmap).text, 1).text  # Git done: API is next

    cards = step_cards(page)

    assert folded_line(cards["2"]) is None  # the next step: its whole card
    assert 'data-evidence-for="2"' in cards["2"]
    assert (
        folded_line(cards["1"])
        == "1. Git Done · self-reported Beginner → Intermediate · 20 h · about 2 weeks"
    )
    assert (
        folded_line(cards["3"])
        == "3. API › REST API To do none → Intermediate · 30 h · about 3 weeks"
    )
    assert all(folded_line(cards[p]) for p in "134567")


def test_a_roadmap_with_every_step_done_has_no_step_open(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    for done in range(1, 8):
        page = complete(client, page, done).text

    cards = step_cards(client.get(roadmap).text)

    assert len(cards) == 7 and all(folded_line(card) for card in cards.values())


def test_a_refused_submission_on_a_folded_step_comes_back_open_with_its_error(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    response = submit_evidence(client, page, 3, "Too short.")

    assert response.status_code == 422
    card = step_cards(response.text)["3"]
    assert re.search(r"<details[^>]*\bopen\b", card)  # the error is not hidden
    assert 'data-evidence-error="3"' in card
    assert folded_line(step_cards(response.text)["4"])  # the others stay folded


def test_a_folded_step_keeps_its_skill_map_anchor_in_its_summary_line(
    client: TestClient,
) -> None:
    page = client.get(open_python_backend(client)).text

    cards = step_cards(page)

    for position in "234567":  # folded: a link to it lands inside its <details> (#190)
        assert folded_line(cards[position])
        line = re.search(r"<summary[^>]*>(.*?)</summary>", cards[position], re.S)
        assert line and f'<h4 id="step-{position}"' in line[1]
    assert '<h4 id="step-1"' in cards["1"]  # the open next step too
