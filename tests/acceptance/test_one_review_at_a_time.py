"""Evidence is reviewed, and paid for, once (#314, D70): while a review of a roadmap's evidence
runs, another request is refused before the AI is asked. That the website keeps what was typed is
tested in `frontend/e2e/roadmap.spec.ts`."""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, select

from app import evidence
from app.domain.evidence import ReviewAnswer, Verdict
from app.evidence import PendingReview, start_review
from app.models import Roadmap as StoredRoadmap
from app.models import RunningCheck
from app.roadmaps import Roadmaps
from app.running_checks import Elsewhere
from tests.acceptance.test_api_roadmaps import make_roadmap, problem_type
from tests.acceptance.test_cap_progress import EVIDENCE, HINT, ReviewWhileAnotherWriteLands
from tests.acceptance.test_changed_while_searching import once
from tests.conftest import FakeChatModel, server_error, use_chat_models
from tests.unit.test_concurrent_writes import at_once

PATIENCE = 20.0  # seconds: only a test that hangs ever waits for so long
DONE = ReviewAnswer(verdict=Verdict.DONE)
NOT_YET = ReviewAnswer(verdict=Verdict.NOT_YET, hint=HINT)
OTHER_EVIDENCE = {
    "text": "I rebased a branch <by hand> and solved two conflicts.",
    "link": "https://example.com/my-other-repo",
    "ai_use": "It explained what a rebase does.",
}


@dataclass(frozen=True, slots=True)
class Roadmap:
    """A roadmap, whose steps are used over the JSON API."""

    client: TestClient
    url: str  # `/api/v1/roadmaps/{id}`

    def path(self) -> dict[str, Any]:
        return self.client.get(f"{self.url}/path").json()

    def step(self, position: int = 1) -> dict[str, Any]:
        return self.path()["steps"][position - 1]

    def submit(
        self, step_id: int | None = None, sent: dict[str, str] | None = None
    ) -> httpx2.Response:
        url = f"{self.url}/steps/{step_id or self.step()['id']}/evidence"
        return self.client.post(url, json=sent or {"text": EVIDENCE})

    def mark_done(self) -> httpx2.Response:
        return self.client.post(f"{self.url}/steps/{self.step()['id']}/completion")

    def verdicts(self) -> list[str | None]:
        """Of the attempts at the first step, the latest first."""
        url = f"{self.url}/steps/{self.step()['id']}/evidence"
        return [attempt["verdict"] for attempt in self.client.get(url).json()]

    def assert_refused_as_running(self, answer: httpx2.Response) -> None:
        assert answer.status_code == 409
        assert problem_type(answer) == "review-running"
        assert answer.json()["detail"] == evidence.REVIEW_RUNNING


@pytest.fixture
def roadmap(client: TestClient) -> Roadmap:
    return Roadmap(client, make_roadmap(client))


def reviewed_while(
    client: TestClient, meanwhile: Callable[[], object], answer: ReviewAnswer = DONE
) -> FakeChatModel:
    """The AI gives `answer`; `meanwhile` runs once, in other requests, during its first call."""
    model = ReviewWhileAnotherWriteLands(answer=answer, meanwhile=once(meanwhile))
    use_chat_models(client, model)
    return model


def paid(model: FakeChatModel) -> int:
    """How many reviews the AI was asked for."""
    return sum(prompt.startswith("You review a developer's evidence") for prompt in model.received)


# --- The second request ---


def test_a_second_review_of_a_step_is_refused_while_the_first_runs_and_pays_nothing(
    client: TestClient, roadmap: Roadmap
) -> None:
    refused: list[httpx2.Response] = []
    model = reviewed_while(client, lambda: refused.append(roadmap.submit(sent=OTHER_EVIDENCE)))

    first = roadmap.submit()

    assert first.status_code == 200
    roadmap.assert_refused_as_running(refused[0])
    assert paid(model) == 1
    assert roadmap.verdicts() == ["done"]
    assert roadmap.path()["version"] == 2


def test_a_step_that_a_re_plan_gave_a_new_id_is_still_under_review(
    client: TestClient, roadmap: Roadmap
) -> None:
    refused: list[httpx2.Response] = []
    before = roadmap.step()["id"]

    def re_plan_and_submit() -> None:
        added = {"name": "Elixir", "level": "Beginner"}
        assert client.post(f"{roadmap.url}/gap/additions", json=added).status_code < 300
        assert roadmap.step()["id"] != before
        refused.append(roadmap.submit())

    model = reviewed_while(client, re_plan_and_submit)

    roadmap.submit()

    roadmap.assert_refused_as_running(refused[0])
    assert paid(model) == 1


def test_another_step_of_the_roadmap_waits_for_its_turn(
    client: TestClient, roadmap: Roadmap
) -> None:
    """A done review re-plans the path, so a review of another step would be paid for nothing."""
    refused: list[httpx2.Response] = []
    second = roadmap.step(2)["id"]
    model = reviewed_while(client, lambda: refused.append(roadmap.submit(second)))

    roadmap.submit()

    roadmap.assert_refused_as_running(refused[0])
    assert paid(model) == 1
    assert roadmap.submit(roadmap.step(2)["id"]).status_code == 200


def test_a_review_of_another_roadmap_runs_at_the_same_time(
    client: TestClient, roadmap: Roadmap
) -> None:
    other = make_roadmap(client, template_id="ai-engineer")
    answers: list[httpx2.Response] = []
    model = reviewed_while(client, lambda: answers.append(Roadmap(client, other).submit()), NOT_YET)

    roadmap.submit()

    assert answers[0].status_code == 200
    assert paid(model) == 2


def test_of_two_reviews_sent_at_the_same_moment_one_asks_the_ai(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both have seen that the step is to do before either claims it, and the review lasts until
    the other request has its answer."""
    step = roadmap.step()["id"]
    together = threading.Barrier(2, timeout=PATIENCE)
    claim = evidence.claim_check
    refused = threading.Event()

    def claim_together(*args: Any, **kwargs: Any) -> Any:
        together.wait()
        claimed = claim(*args, **kwargs)
        if isinstance(claimed, Elsewhere):
            refused.set()
        return claimed

    monkeypatch.setattr(evidence, "claim_check", claim_together)
    model = reviewed_while(client, lambda: refused.wait(PATIENCE))

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: roadmap.submit(step), range(2)))

    first, second = sorted(answers, key=lambda answer: answer.status_code)
    assert first.status_code == 200
    roadmap.assert_refused_as_running(second)
    assert paid(model) == 1
    assert roadmap.verdicts() == ["done"]


def test_of_two_claims_written_at_the_same_moment_one_is_given(client: TestClient) -> None:
    """The second one writes its claim while the transaction of the first one is open."""
    roadmap_id = int(make_roadmap(client).rsplit("/", 1)[1])
    client.get(f"/api/v1/roadmaps/{roadmap_id}/path")  # planned
    app = cast(FastAPI, client.app)

    def start(roadmaps: Roadmaps) -> object:
        roadmap = roadmaps.session.get_one(StoredRoadmap, roadmap_id)
        version = roadmaps.latest_version(roadmap)
        assert version is not None
        return start_review(roadmaps, roadmap, version.steps[0], {"text": EVIDENCE})

    started = at_once(app.state.engine, app.state.skill_graph, start, start)

    assert {type(one) for one in started} == {Elsewhere, PendingReview}


def test_a_review_that_ends_just_before_the_second_one_starts_is_not_paid_again(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second request has seen the step to do; the first one completes it before the
    second claims the review."""
    model = FakeChatModel(answer=DONE)
    use_chat_models(client, model)
    step = roadmap.step()["id"]
    firsts: list[httpx2.Response] = []
    first = once(lambda: firsts.append(roadmap.submit(step)))
    claim = evidence.claim_check

    def claim_after_the_first(*args: Any, **kwargs: Any) -> Any:
        first()
        return claim(*args, **kwargs)

    monkeypatch.setattr(evidence, "claim_check", claim_after_the_first)

    second = roadmap.submit(step)

    assert (firsts[0].status_code, second.status_code) == (200, 409)
    assert paid(model) == 1
    assert roadmap.verdicts() == ["done"]
    assert roadmap.submit(roadmap.step(2)["id"]).status_code == 200  # nothing is left claimed


# --- A review that gives no verdict frees the step ---


@pytest.mark.parametrize("first", [NOT_YET, None], ids=["not yet", "AI failed"])
def test_after_a_review_without_a_done_verdict_the_next_one_runs_at_once(
    client: TestClient, roadmap: Roadmap, first: ReviewAnswer | None
) -> None:
    use_chat_models(client, FakeChatModel(answer=first, error=None if first else server_error()))
    assert roadmap.submit().status_code == 200
    use_chat_models(client, FakeChatModel(answer=DONE))

    assert roadmap.submit().status_code == 200

    assert roadmap.verdicts() == ["done", first and first.verdict]


def test_a_review_that_could_not_be_stored_frees_the_step(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_chat_models(client, FakeChatModel(answer=DONE))
    with monkeypatch.context() as broken:
        broken.setattr(
            Roadmaps,
            "complete",
            lambda self, *_: self.session.exec(text("SELECT * FROM no_such_table")),
        )
        with pytest.raises(DBAPIError):
            roadmap.submit()

    assert roadmap.submit().status_code == 200


@pytest.mark.parametrize("breaks", ["can_complete", "commit"])
def test_an_error_just_after_the_claim_frees_the_step(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch, breaks: str
) -> None:
    use_chat_models(client, FakeChatModel(answer=DONE))
    claim = evidence.claim_check

    def claim_then_break(session: Session, *args: Any) -> object:
        claimed = claim(session, *args)
        left = [1]
        owner: Any = Roadmaps if breaks == "can_complete" else session
        real = getattr(owner, breaks)

        def broken(*args: Any) -> object:
            if left:
                left.pop()
                session.exec(text("SELECT * FROM no_such_table"))  # pyright: ignore
            return real(*args)

        monkeypatch.setattr(owner, breaks, broken)
        return claimed

    with monkeypatch.context() as patched:
        patched.setattr(evidence, "claim_check", claim_then_break)
        with pytest.raises(DBAPIError):
            roadmap.submit()

    assert roadmap.submit().status_code == 200


def test_a_cancelled_review_frees_the_step(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def cancelled(*_: object, **__: object) -> None:
        raise asyncio.CancelledError

    use_chat_models(client, FakeChatModel(answer=DONE))
    with monkeypatch.context() as stopped:
        stopped.setattr(evidence, "review_evidence", cancelled)
        with pytest.raises(BaseException):  # noqa: B017 - what the test client makes of it
            roadmap.submit()

    assert roadmap.submit().status_code == 200


def test_the_review_of_a_process_that_died_blocks_the_step_until_its_time_is_over(
    client: TestClient, roadmap: Roadmap, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first process dies during the AI call: nothing of its own ends the claim."""
    app = cast(FastAPI, client.app)
    claims: list[RunningCheck] = []

    def look() -> None:
        with Session(app.state.engine) as session:
            claims.extend(session.exec(select(RunningCheck)).all())

    model = reviewed_while(client, look, NOT_YET)
    roadmap.submit()
    (claim,) = claims
    most = timedelta(seconds=app.state.llm_deadline_seconds) + timedelta(minutes=1)
    assert datetime.now(UTC) < claim.claimed_until < datetime.now(UTC) + most

    def as_the_dead_one_left_it(until: datetime) -> None:
        with Session(app.state.engine) as session:
            (kept,) = session.exec(select(RunningCheck)).all()
            kept.claimed_until, kept.answered_at = until, None
            session.commit()

    as_the_dead_one_left_it(claim.claimed_until)
    roadmap.assert_refused_as_running(roadmap.submit())
    as_the_dead_one_left_it(datetime.now(UTC))

    assert roadmap.submit().status_code == 200
    assert paid(model) == 2


# --- "Mark as done (self-reported)" during a review ---


@pytest.mark.parametrize("answer", [DONE, NOT_YET, None], ids=["done", "not yet", "AI failed"])
def test_a_step_marked_done_during_its_review_stays_self_reported_and_keeps_the_attempt(
    client: TestClient, roadmap: Roadmap, answer: ReviewAnswer | None
) -> None:
    marked: list[int] = []
    model = ReviewWhileAnotherWriteLands(
        answer=answer,
        error=None if answer else server_error(),
        meanwhile=once(lambda: marked.append(len(roadmap.mark_done().text))),
    )
    use_chat_models(client, model)

    reviewed = roadmap.submit()

    assert marked
    assert roadmap.step()["status"] == "done_self_reported"
    assert roadmap.path()["version"] == 2
    assert roadmap.verdicts() == [answer and answer.verdict]
    assert reviewed.status_code == (409 if answer is DONE else 200)
    if answer is DONE:
        assert problem_type(reviewed) == "step-already-done"
