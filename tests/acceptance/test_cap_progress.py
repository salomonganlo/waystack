"""Capability 4 — progress check, over the JSON API (TestClient + temporary SQLite)."""

import asyncio
import threading
from collections.abc import Callable
from dataclasses import replace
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
from app.domain.evidence import ReviewAnswer, Verdict
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph
from app.models import Developer, EvidenceSubmission, GapAdjustment, Roadmap
from app.roadmaps import Roadmaps
from tests.acceptance.test_cap_gap import (
    API,
    DOCKER,
    FASTAPI,
    GIT,
    PYTHON,
    by_skill,
    choose_template,
    exclude,
    gap_of,
)
from tests.acceptance.test_cap_path import (
    STILL_NEEDED,
    V1,
    V1_SKILLS,
    diff,
    open_python_backend,
    order,
    path_of,
    stored_versions,
)
from tests.acceptance.test_cap_profile import (
    SESSION,
    add_graph_skill,
    create_developer,
    profile_skills,
)
from tests.conftest import (
    LOCAL_URL,
    CsrfTestClient,
    FakeChatModel,
    use_chat_models,
)


def step_url(roadmap: str, path: dict[str, Any], position: int) -> str:
    """The URL of the step at `position` of `path`, one version of the roadmap's path."""
    (step,) = [step for step in path["steps"] if step["position"] == position]
    return f"{roadmap}/steps/{step['id']}"


def complete(
    client: TestClient, roadmap: str, position: int, path: dict[str, Any] | None = None
) -> httpx2.Response:
    """Mark the step at `position` as done: of the latest path, or of `path` as read before."""
    return client.post(
        f"{step_url(roadmap, path or path_of(client, roadmap), position)}/completion"
    )


def problem(response: httpx2.Response) -> tuple[int, str]:
    return response.status_code, response.json()["type"].removeprefix("urn:waystack:problem:")


def statuses(path: dict[str, Any]) -> dict[int | str, str]:
    return {skill: step["status"] for skill, step in by_skill(path["steps"]).items()}


def test_completing_the_next_step_leaves_the_years_of_the_skill_as_they_are(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    path = complete(client, roadmap, 1).json()  # Git: Beginner → Intermediate

    assert statuses(path)[GIT] == "done_self_reported"
    assert path["next_step_id"] == by_skill(path["steps"])[API]["id"]
    assert profile_skills(client)[GIT] == ("Intermediate", 1, "manual")


def test_a_skill_missing_from_the_profile_is_added_at_the_target_level(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    complete(client, roadmap, 2)  # API: missing → Beginner (implied by REST API)

    assert profile_skills(client)[API] == ("Beginner", 0, "progress")


def test_a_higher_level_already_in_the_profile_is_kept(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    add_graph_skill(client, API, "Expert", 6)  # raised by hand after the path was made

    complete(client, roadmap, 2)  # API: target Beginner

    assert profile_skills(client)[API] == ("Expert", 6, "manual")


def test_completing_a_step_re_plans_into_one_new_version_that_names_it_completed(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)

    path = complete(client, roadmap, 1).json()

    assert stored_versions(client, roadmap) == [V1, V1]
    assert path["version"] == 2
    assert diff(path) == {
        GIT: ("kept", "completed"),
        **dict.fromkeys(V1_SKILLS[1:], STILL_NEEDED),
    }


def test_a_step_of_an_earlier_version_cannot_be_completed_and_raises_no_level(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    first = path_of(client, roadmap)
    complete(client, roadmap, 1)  # version 2

    assert problem(complete(client, roadmap, 2, first)) == (409, "stale-step")

    assert path_of(client, roadmap)["progress"]["done"] == 1
    assert API not in profile_skills(client)


def test_completing_a_done_step_again_leaves_the_profile_alone(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    first = path_of(client, roadmap)
    complete(client, roadmap, 1)
    add_graph_skill(client, GIT, "Beginner", 1)  # lowered by hand after completing

    assert problem(complete(client, roadmap, 1, first)) == (409, "step-already-done")

    assert profile_skills(client)[GIT] == ("Beginner", 1, "manual")


def test_an_unknown_step_of_the_developers_roadmap_returns_404(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    assert client.post(f"{roadmap}/steps/999/completion").status_code == 404


def test_progress_counts_up_to_roadmap_complete_with_no_next_step(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    path = path_of(client, roadmap)

    for done in range(1, 8):
        path = complete(client, roadmap, done).json()
        assert (path["progress"]["done"], path["progress"]["total"]) == (done, 7)
        assert list(statuses(path).values()).count("pending") == 7 - done
        if done < 7:
            assert path["next_step_id"] == path["steps"][done]["id"]  # the first not done

    assert (path["progress"]["complete"], path["next_step_id"]) == (True, None)


def test_a_read_racing_a_completion_does_not_undo_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    roadmap_url = open_python_backend(client)
    app = cast(FastAPI, client.app)
    graph = app.state.skill_graph

    with Session(app.state.engine) as view:  # a read, in its own session
        roadmap = view.get(Roadmap, int(roadmap_url.rsplit("/", 1)[1]))
        assert roadmap is not None
        developer = view.get(Developer, roadmap.developer_id)
        assert developer is not None
        roadmaps = Roadmaps(view, graph, developer)
        gap = roadmaps.gap(roadmap)
        first = path_of(client, roadmap_url)
        # The read re-plans version 1 (a change it saw: Docker left out) into version 2 …
        stale = replace(gap, items=gap.items[:-1], excluded=(DOCKER,))
        monkeypatch.setattr(roadmaps, "gap", lambda _: stale)

        @event.listens_for(view, "before_flush", once=True)
        def complete_meanwhile(*_: object) -> None:  # … while Git is completed first
            complete(client, roadmap_url, 1, first)

        version = roadmaps.current_path(roadmap)

        assert version.number == 2
        assert version.steps[0].status == "done_self_reported"

    assert stored_versions(client, roadmap_url) == [V1, V1]
    assert statuses(path_of(client, roadmap_url))[GIT] == "done_self_reported"


type Write = Callable[[Session, SkillGraph, Roadmap, Developer], object]


def complete_while_another_write_lands_first(
    client: TestClient, roadmap_url: str, position: int, write: Write
) -> httpx2.Response:
    """Complete the step at `position`, while `write` commits in its own session after the
    completion's checks and before its first write, as a concurrent request finishing in
    between would."""
    app = cast(FastAPI, client.app)
    path = path_of(client, roadmap_url)

    def other_request(*_: object) -> None:
        with Session(app.state.engine) as other:
            roadmap = other.get(Roadmap, int(roadmap_url.rsplit("/", 1)[1]))
            assert roadmap is not None
            developer = other.get(Developer, roadmap.developer_id)
            assert developer is not None
            write(other, app.state.skill_graph, roadmap, developer)

    event.listen(Session, "before_flush", other_request, once=True)
    try:
        return complete(client, roadmap_url, position, path)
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
    roadmap = open_python_backend(client)

    response = complete_while_another_write_lands_first(client, roadmap, 2, other_write)  # API

    assert response.status_code == 409
    path = path_of(client, roadmap)
    assert path["version"] == 2
    assert statuses(path).get(GIT, "pending") == "pending"  # not completed by position
    assert len(stored_versions(client, roadmap)) == 2
    assert profile_skills(client)[GIT] == ("Beginner", 1, "manual")


# A completion of Git raises its row in the profile. SQLite locks the whole database for any
# write, Postgres only the rows written: these are the ones the completion needs.
LOCK_THE_PROFILE = text("UPDATE profileskill SET years = years")


def test_a_completion_waits_for_a_simultaneous_write_instead_of_failing(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    first = path_of(client, roadmap)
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
            response = complete(client, roadmap, 1, first)
            waited = released.is_set()
        finally:
            finish.join()

    assert waited
    assert response.status_code == 200
    assert statuses(response.json())[GIT] == "done_self_reported"


HELD = 5.0  # how long the lock is held at most: well inside the busy timeout (15 s)


def test_a_request_waiting_for_the_write_lock_does_not_hold_up_the_others(
    client: CsrfTestClient,
) -> None:
    """The lock is released only once another read is served (or after `HELD`, if it never
    is): the outcome, not the clock, shows that the read did not wait (#221)."""
    roadmap = open_python_backend(client)
    git = step_url(roadmap, path_of(client, roadmap), 1)
    app = cast(FastAPI, client.app)
    served, released = threading.Event(), threading.Event()
    token_header = {HEADER_NAME: client.session_token()}  # this request skips the test client

    async def complete_and_meanwhile_read_the_session() -> tuple[bool, int, bool, httpx2.Response]:
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=LOCAL_URL, cookies=dict(client.cookies)
        ) as http:
            completion = asyncio.create_task(http.post(f"{git}/completion", headers=token_header))
            await asyncio.sleep(0.2)  # the completion is now waiting for the lock
            read = await http.get(SESSION)
            released_first = released.is_set()  # read before the release can start
            still_waiting = not completion.done()
            served.set()
            return released_first, read.status_code, still_waiting, await completion

    def release(other: Connection) -> None:
        served.wait(HELD)  # a read stuck behind the completion is never served
        other.commit()
        released.set()

    with app.state.engine.connect() as other:  # another request is writing, and holds the lock
        other.execute(LOCK_THE_PROFILE)
        finish = threading.Thread(target=release, args=(other,))
        finish.start()
        try:
            released_first, read_status, still_waiting, completion = asyncio.run(
                complete_and_meanwhile_read_the_session()
            )
        finally:
            finish.join()

    assert read_status == 200  # served …
    assert not released_first  # … before the lock was released …
    assert still_waiting  # … while the completion still waited for it
    assert completion.status_code == 200
    assert statuses(completion.json())[GIT] == "done_self_reported"


def test_when_the_path_changes_each_change_is_a_new_version_with_its_reason(
    client: TestClient,
) -> None:
    create_developer(client)
    fastapi = add_graph_skill(client, FASTAPI, "Beginner", 1).headers["location"]
    roadmap = choose_template(client, "python-backend")
    path = path_of(client, roadmap)
    first = list(by_skill(path["steps"]))
    assert path["version"] == 1
    assert DOCKER in first

    # 1. Complete step 1: kept as done, named "completed"; the next step moves on.
    path = complete(client, roadmap, 1).json()
    assert path["version"] == 2
    assert diff(path)[first[0]] == ("kept", "completed")
    assert path["next_step_id"] == path["steps"][1]["id"]

    # 2. Exclude Docker: dropped, "excluded by you"; step 1 stays done.
    exclude(client, roadmap, DOCKER)
    path = path_of(client, roadmap)
    assert path["version"] == 3
    assert diff(path)[DOCKER] == ("dropped", "excluded by you")
    assert diff(path)[first[0]] == ("kept", "completed")

    # 3. Raise FastAPI to its target in the profile: dropped with that reason.
    client.put(fastapi, json={"level": "Intermediate", "years": 1})
    path = path_of(client, roadmap)
    assert path["version"] == 4
    assert diff(path)[FASTAPI] == ("dropped", "already at target level in your profile")

    assert list(by_skill(path["steps"])) == [s for s in first if s not in (DOCKER, FASTAPI)]
    assert statuses(path)[first[0]] == "done_self_reported"
    assert path["next_step_id"] == path["steps"][1]["id"]  # the first step not done
    assert len(stored_versions(client, roadmap)) == 4

    # Earlier versions keep their own steps and statuses.
    version_1 = statuses(client.get(f"{roadmap}/path/versions/1").json())
    assert (list(version_1), version_1[first[0]]) == (first, "pending")
    version_2 = statuses(client.get(f"{roadmap}/path/versions/2").json())
    assert version_2[first[0]] == "done_self_reported"
    assert DOCKER in version_2


def test_progress_in_one_roadmap_shrinks_the_gap_of_a_new_one_and_leaves_it_unchanged(
    client: TestClient,
) -> None:
    roadmap_a = open_python_backend(client)  # Python backend: FastAPI to Intermediate
    complete(client, roadmap_a, 4)  # FastAPI done
    a_before = path_of(client, roadmap_a)

    roadmap_b = choose_template(client, "ai-engineer")

    b_steps = order(client, roadmap_b)
    assert b_steps  # AI engineer still has skills to learn
    # FastAPI: Beginner wanted, Intermediate in the profile; Python: Advanced in the profile.
    assert not {FASTAPI, PYTHON} & set(b_steps)
    assert {FASTAPI, PYTHON} <= set(by_skill(gap_of(client, roadmap_b)["covered"]))

    client.post(f"{roadmap_a}/activation")

    assert path_of(client, roadmap_a) == a_before  # no re-plan on the way back
    assert statuses(a_before)[FASTAPI] == "done_self_reported"


# Evidence: the developer submits a written answer (and optionally a public link) for a
# step's checkpoint, and the review decides whether the step is done.

EVIDENCE = "I built a small FastAPI service and wrote tests for each endpoint."
HINT = "Add a test for the 404 path of your GET endpoint, then submit again."


def submit_evidence(
    client: TestClient,
    roadmap: str,
    position: int,
    text: str = EVIDENCE,
    link: str | None = None,
    ai_use: str | None = None,
) -> httpx2.Response:
    return client.post(
        f"{step_url(roadmap, path_of(client, roadmap), position)}/evidence",
        json={"text": text, "link": link, "ai_use": ai_use},
    )


def attempts(client: TestClient, roadmap: str, position: int = 1) -> list[dict[str, Any]]:
    """The evidence submitted for the step at `position`, newest first."""
    url = step_url(roadmap, path_of(client, roadmap), position)
    return client.get(f"{url}/evidence").json()


@pytest.mark.parametrize(
    ("text", "link", "error"),
    [
        ("Too short.", None, "Write 20 to 10,000 characters"),
        ("x" * 10_001, None, "Write 20 to 10,000 characters"),
        ("   " + "x" * 19 + "   ", None, "Write 20 to 10,000 characters"),  # spaces don't count
        (EVIDENCE, "javascript:alert(1)", "The link must start with http:// or https://"),
        (EVIDENCE, "not a link", "The link must start with http:// or https://"),
    ],
)
def test_invalid_evidence_says_what_to_write_and_is_not_reviewed(
    client: TestClient, text: str, link: str | None, error: str
) -> None:
    roadmap = open_python_backend(client)
    model = FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE))
    use_chat_models(client, model)

    response = submit_evidence(client, roadmap, 1, text, link)

    assert response.status_code == 422
    assert error in response.json()["errors"][0]["message"]
    assert model.received == []  # refused before the paid review
    assert attempts(client, roadmap) == []


def test_a_not_yet_review_leaves_the_level_and_each_attempt_is_listed(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)))

    answer = submit_evidence(client, roadmap, 1).json()
    submit_evidence(client, roadmap, 1)

    assert (answer["verdict"], answer["hint"]) == ("not_yet", HINT)
    path = path_of(client, roadmap)
    assert path["next_step_id"] == path["steps"][0]["id"]
    assert [attempt["verdict"] for attempt in attempts(client, roadmap)] == ["not_yet"] * 2
    assert profile_skills(client)[GIT] == ("Beginner", 1, "manual")


def test_a_done_review_completes_the_step_raises_the_level_and_moves_next(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))

    path = submit_evidence(client, roadmap, 1).json()["path"]  # Git: Beginner → Intermediate

    assert path["version"] == 2
    assert diff(path)[GIT] == ("kept", "completed")
    assert statuses(path)[GIT] == "done"  # reviewed, not self-reported
    assert path["next_step_id"] == path["steps"][1]["id"]
    assert path["progress"]["done"] == 1
    assert profile_skills(client)[GIT] == ("Intermediate", 1, "manual")


def test_a_version_keeps_each_step_status_as_of_that_version(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    use_chat_models(client, FakeChatModel(answer=ReviewAnswer(verdict=Verdict.DONE)))
    submit_evidence(client, roadmap, 1)  # Git, reviewed: v2
    complete(client, roadmap, 2)  # the API step, self-reported: v3

    versions = [client.get(f"{roadmap}/path/versions/{n}").json() for n in (1, 3)]

    assert [list(statuses(version).values()) for version in versions] == [
        ["pending"] * 7,
        ["done", "done_self_reported"] + ["pending"] * 5,
    ]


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


def test_a_done_review_whose_step_was_replaced_meanwhile_raises_no_level(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    first = path_of(client, roadmap)
    use_chat_models(
        client,
        ReviewWhileAnotherWriteLands(
            answer=ReviewAnswer(verdict=Verdict.DONE),
            meanwhile=lambda: complete(client, roadmap, 2, first),  # API, in another tab
        ),
    )

    assert problem(submit_evidence(client, roadmap, 1)) == (409, "stale-step")

    assert [attempt["verdict"] for attempt in attempts(client, roadmap, 2)] == ["done"]
    assert profile_skills(client)[GIT] == ("Beginner", 1, "manual")


AI_USE = "I asked the assistant for a first draft, then rewrote the error handling myself."


def test_the_answer_about_ai_use_is_stored_trimmed_with_the_evidence(client: TestClient) -> None:
    roadmap = open_python_backend(client)

    assert submit_evidence(client, roadmap, 1, ai_use=f"  {AI_USE}  ").status_code == 200

    with Session(cast(FastAPI, client.app).state.engine) as session:
        assert [attempt.ai_use for attempt in session.exec(select(EvidenceSubmission))] == [AI_USE]
