"""Demo seeds: reset the local database and create three invented developers.

    uv run python scripts/seed_demo.py --yes

`--configured-database` resets `DATABASE_URL` even when it is not the local default; the
Docker volume's database needs it (`make seed-docker`).

The seeds go through the app itself (its routes and completion code), so they stay valid
as the app changes. Nothing here calls the LLM, Tavily or GitHub: the chat models and
Tavily are switched off for the run, and goal templates plan without the AI.
"""

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import URL, Engine, NullPool, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, create_engine

from app.config import Settings
from app.csrf import verify_csrf
from app.db import connect_args
from app.domain.evidence import Evidence, Review, Verdict
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.llm.factory import ChatModels
from app.main import create_app
from app.models import Developer, EvidenceSubmission, Roadmap, Step
from app.roadmaps import Roadmaps
from app.web import get_chat_models, get_link_reader, get_resource_search

LOCAL_DATABASE_URL: str = Settings.model_fields["database_url"].default
"""The only database the command resets: the developer's `waystack-dev.db`."""

PYTHON_DEV = ("Maya Python", "python.dev@example.com")
FRONTEND_DEV = ("Leo Frontend", "frontend.dev@example.com")
NEWCOMER = ("Sam Newcomer", "new.dev@example.com")

REVIEWED_EVIDENCE = (
    "Demo data: I finished the checkpoint and wrote up what I built and how I tested it."
)


def seed_demo(settings: Settings) -> None:
    """Empty the database of `settings`, migrate it to head and fill it."""
    _reset_database(settings)
    graph = load_skill_graph(settings.skill_graph_path)
    app = create_app(settings)
    app.dependency_overrides[verify_csrf] = lambda: None  # no browser here: nothing to forge
    app.dependency_overrides[get_chat_models] = lambda: ChatModels((), outage=settings.ai_outage)
    app.dependency_overrides[get_link_reader] = lambda: None
    app.dependency_overrides[get_resource_search] = lambda: None
    with TestClient(app) as client:
        engine: Engine = app.state.engine
        _python_developer(client, engine, graph)
        _frontend_developer(client, graph)
        _create_developer(client, *NEWCOMER)


LOCAL_POSTGRES_DATABASES = re.compile(r"waystack_(dev|agent|scratch|test)(_\w+)?")
"""The only Postgres databases a reset may empty: never the hosted one."""


def _reset_database(settings: Settings) -> None:
    url = make_url(settings.database_url)
    match url.get_backend_name():
        case "postgresql":
            _empty_postgres(url, settings.database_busy_timeout_seconds)
        case "sqlite" if url.database:
            _delete_database_files(url.database)
        case _:
            raise ValueError("only a SQLite database file or a local Postgres one can be reset")


def _empty_postgres(url: URL, wait_seconds: float) -> None:
    """Drop every table with its schema; a running app that holds one makes this wait."""
    if not LOCAL_POSTGRES_DATABASES.fullmatch(url.database or ""):
        raise ValueError(f"{url.database!r} is not a local Waystack database: it is never reset")
    args = connect_args(url.render_as_string(hide_password=False), wait_seconds)
    with create_engine(url, poolclass=NullPool, connect_args=args).begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


def _delete_database_files(database: str) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)


def _create_developer(client: TestClient, name: str, email: str) -> None:
    """Make the developer and sign in as them."""
    response = client.post("/developers", data={"display_name": name, "email": email})
    response.raise_for_status()


def _add_skill(client: TestClient, graph: SkillGraph, name: str, level: str, years: int) -> None:
    skill = graph.find_by_name(name)
    assert skill is not None, f"{name} is not in the skill graph"
    data = {"skill_id": str(skill.id), "level": level, "years": str(years)}
    client.post("/profile/skills", data=data).raise_for_status()


def _choose_goal(client: TestClient, template_id: str, **answers: str) -> str:
    """The goal template's roadmap, made and opened; returns its page path."""
    data = {"template_id": template_id, "hours_per_week": "8", "preferred_format": "hands-on"}
    response = client.post("/roadmaps", data=data | answers)
    response.raise_for_status()
    return response.url.path


def _python_developer(client: TestClient, engine: Engine, graph: SkillGraph) -> None:
    """Python backend, two steps in: the first reviewed done, the second self-reported."""
    _create_developer(client, *PYTHON_DEV)
    _add_skill(client, graph, "Python", "Intermediate", 3)
    _add_skill(client, graph, "Git", "Beginner", 2)
    _add_skill(client, graph, "SQL", "Beginner", 1)
    page = _choose_goal(client, "python-backend")
    client.get(page).raise_for_status()  # the redirect already made version 1; shows the page works
    roadmap_id = int(page.rsplit("/", 1)[1])
    with Session(engine) as session:
        roadmap = session.get_one(Roadmap, roadmap_id)
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, roadmap.developer_id))
        _record_reviewed_step(roadmaps, roadmap)
        step = _next_pending_step(roadmaps, roadmap)
        step_id = step.id
    client.post(f"/roadmaps/{roadmap_id}/steps/{step_id}/completion").raise_for_status()


def _next_pending_step(roadmaps: Roadmaps, roadmap: Roadmap) -> Step:
    version = roadmaps.latest_version(roadmap)
    assert version is not None
    return next(step for step in version.steps if step.status is StepStatus.PENDING)


def _record_reviewed_step(roadmaps: Roadmaps, roadmap: Roadmap) -> None:
    """The next step done with a stored "done" review, as accepted evidence leaves it."""
    assert roadmap.id is not None  # a stored roadmap
    step = _next_pending_step(roadmaps, roadmap)
    roadmaps.session.add(
        EvidenceSubmission.storing(
            roadmap.id,
            step,
            Evidence(text=REVIEWED_EVIDENCE),
            Review(Verdict.DONE),
            link_read=None,
        )
    )
    roadmaps.session.commit()
    refusal = roadmaps.complete(step, StepStatus.DONE)
    assert refusal is None, refusal


def _frontend_developer(client: TestClient, graph: SkillGraph) -> None:
    """An older React frontend roadmap with gap adjustments, then a fresh AI engineer one."""
    _create_developer(client, *FRONTEND_DEV)
    for name, level, years in [
        ("HTML", "Advanced", 5),
        ("CSS", "Advanced", 5),
        ("JavaScript", "Advanced", 5),
        ("React.js", "Intermediate", 3),
        ("TypeScript", "Beginner", 1),
    ]:
        _add_skill(client, graph, name, level, years)
    react = _choose_goal(client, "react-frontend")
    docker = graph.find_by_name("Docker")
    assert docker is not None
    # Docker joins the gap first: only a skill in the gap can be excluded.
    added = {"name": "Docker", "level": "Beginner"}
    client.post(f"{react}/additions", data=added).raise_for_status()
    client.post(f"{react}/exclusions", data={"skill_id": str(docker.id)}).raise_for_status()
    added = {"name": "Rust", "level": "Beginner"}
    client.post(f"{react}/additions", data=added).raise_for_status()
    client.get(react).raise_for_status()  # the page replans after the adjustments
    _choose_goal(client, "ai-engineer", hours_per_week="5")  # active; version 1 only


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reset the local database to the demo data.")
    parser.add_argument("--yes", action="store_true", help="confirm that the database is reset")
    parser.add_argument(
        "--configured-database",
        action="store_true",
        help="reset DATABASE_URL even when it is not the local default (the Docker volume)",
    )
    args = parser.parse_args(argv)
    settings = settings or Settings()
    if not args.yes:
        print("Refusing: this deletes the local database. Run again with --yes.", file=sys.stderr)
        return 2
    if settings.database_url != LOCAL_DATABASE_URL and not args.configured_database:
        print(
            "Refusing: DATABASE_URL is not the local default database"
            f" ({LOCAL_DATABASE_URL}); the seed only resets that one.",
            file=sys.stderr,
        )
        return 2
    seed_demo(settings)
    print("Seeded 3 demo developers")
    return 0
