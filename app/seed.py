"""Demo seeds: reset the local database and create three invented developers.

    uv run python scripts/seed_demo.py --yes

Without a flag it resets only the developer's own database: `waystack_dev` on the local
Postgres, or the file `waystack-dev.db`. `--configured-database` resets whatever local one
`DATABASE_URL` names; the Docker volume's database needs it (`make seed-docker`).
`--keep-sqlite-file` (`make dev`) leaves a `waystack-dev.db` that exists as it is: it may hold
data from before Postgres, and only `make seed` asks to reset it.

The seeds go through the app itself (its JSON API and completion code), so they stay valid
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
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app.api.v1.problems import API_PREFIX
from app.config import Settings
from app.csrf import verify_csrf
from app.db import SQLITE_FILE, DatabaseUnavailable, connect_args, new_engine, not_plainly_local
from app.domain.evidence import Evidence, Review, Verdict
from app.domain.path import StepStatus
from app.domain.skill_graph import SkillGraph, load_skill_graph
from app.llm.factory import ChatModels
from app.main import create_app
from app.models import Developer, EvidenceSubmission, Roadmap, Step
from app.roadmaps import Roadmaps
from app.web import get_chat_models, get_link_reader, get_resource_search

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
    # As if the address were set by hand: `make dev` has already told of an earlier SQLite file.
    app = create_app(settings.model_copy(update={"database_url": settings.database_url}))
    app.dependency_overrides[verify_csrf] = lambda: None  # no browser here: nothing to forge
    app.dependency_overrides[get_chat_models] = lambda: ChatModels((), outage=settings.ai_outage)
    app.dependency_overrides[get_link_reader] = lambda: None
    app.dependency_overrides[get_resource_search] = lambda: None
    with TestClient(app, base_url="http://localhost") as client:
        engine: Engine = app.state.engine
        _python_developer(client, engine, graph)
        _frontend_developer(client, graph)
        _create_developer(client, *NEWCOMER)


LOCAL_POSTGRES_DATABASES = re.compile(r"waystack_(dev|agent|scratch|test)(_\w+)?")
"""The only Postgres databases a reset may empty: never the hosted one."""


def reset_refusal(url: URL) -> str | None:
    """Why the database at `url` is never reset; None when it can be."""
    match url.get_backend_name():
        case "postgresql":
            if not LOCAL_POSTGRES_DATABASES.fullmatch(url.database or ""):
                return f"{url.database!r} is not a local Waystack database"
            return not_plainly_local(url)
        case "sqlite" if url.database:
            return None
        case _:
            return "only a SQLite database file or a local Postgres one can be reset"


def is_developers_own(database_url: str) -> bool:
    """Whether `make seed` resets this database, with no flag."""
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite":
        return Path(url.database or "").resolve() == SQLITE_FILE
    return url.database == "waystack_dev" and reset_refusal(url) is None


def _reset_database(settings: Settings) -> None:
    url = make_url(settings.database_url)
    if refusal := reset_refusal(url):
        raise ValueError(f"the database is never reset: {refusal}")
    if url.get_backend_name() == "postgresql":
        _empty_postgres(url, settings.database_busy_timeout_seconds)
    else:
        _delete_database_files(url.database or "")


def _empty_postgres(url: URL, wait_seconds: float) -> None:
    """Drop every table with its schema; a running app that holds one makes this wait."""
    args = connect_args(url.render_as_string(hide_password=False), wait_seconds)
    with new_engine(url, poolclass=NullPool, connect_args=args).begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


def _delete_database_files(database: str) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)


def _create_developer(client: TestClient, name: str, email: str) -> None:
    """Make the developer and sign in as them."""
    new = {"display_name": name, "email": email}
    client.post(f"{API_PREFIX}/developers", json=new).raise_for_status()


def _add_skill(client: TestClient, graph: SkillGraph, name: str, level: str, years: int) -> None:
    skill = graph.find_by_name(name)
    assert skill is not None, f"{name} is not in the skill graph"
    rated = {"skill_id": skill.id, "level": level, "years": years}
    client.post(f"{API_PREFIX}/profile/skills", json=rated).raise_for_status()


def _choose_goal(client: TestClient, template_id: str, *, hours_per_week: int = 8) -> str:
    """The goal template's roadmap, made and with its first path; returns its address."""
    answers = {"hours_per_week": hours_per_week, "preferred_format": "hands-on"}
    chosen = client.post(f"{API_PREFIX}/roadmaps", json={"template_id": template_id} | answers)
    roadmap = f"{API_PREFIX}/roadmaps/{chosen.raise_for_status().json()['id']}"
    _plan(client, roadmap)
    return roadmap


def _plan(client: TestClient, roadmap: str) -> None:
    """Read the path, which makes a new version of it when something changed."""
    client.get(f"{roadmap}/path").raise_for_status()


def _python_developer(client: TestClient, engine: Engine, graph: SkillGraph) -> None:
    """Python backend, two steps in: the first reviewed done, the second self-reported."""
    _create_developer(client, *PYTHON_DEV)
    _add_skill(client, graph, "Python", "Intermediate", 3)
    _add_skill(client, graph, "Git", "Beginner", 2)
    _add_skill(client, graph, "SQL", "Beginner", 1)
    address = _choose_goal(client, "python-backend")
    with Session(engine) as session:
        roadmap = session.get_one(Roadmap, int(address.rpartition("/")[2]))
        roadmaps = Roadmaps(session, graph, session.get_one(Developer, roadmap.developer_id))
        _record_reviewed_step(roadmaps, roadmap)
        step = _next_pending_step(roadmaps, roadmap)
        step_id = step.id
    client.post(f"{address}/steps/{step_id}/completion").raise_for_status()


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
    client.post(f"{react}/gap/additions", json=added).raise_for_status()
    _plan(client, react)
    client.post(f"{react}/gap/exclusions", json={"skill_id": docker.id}).raise_for_status()
    _plan(client, react)
    added = {"name": "Rust", "level": "Beginner"}
    client.post(f"{react}/gap/additions", json=added).raise_for_status()
    _plan(client, react)
    _choose_goal(client, "ai-engineer", hours_per_week=5)  # active; version 1 only


def main(argv: Sequence[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reset the local database to the demo data.")
    parser.add_argument("--yes", action="store_true", help="confirm that the database is reset")
    parser.add_argument(
        "--configured-database",
        action="store_true",
        help="reset the local database DATABASE_URL names, whichever it is (the Docker volume)",
    )
    parser.add_argument(
        "--keep-sqlite-file",
        action="store_true",
        help=f"leave {SQLITE_FILE.name} as it is when it exists (`make dev`)",
    )
    args = parser.parse_args(argv)
    settings = settings or Settings()
    if not args.yes:
        print("Refusing: this deletes the local database. Run again with --yes.", file=sys.stderr)
        return 2
    if not (args.configured_database or is_developers_own(settings.database_url)):
        print(
            "Refusing: DATABASE_URL is neither waystack_dev on this machine's Postgres nor"
            f" {SQLITE_FILE.name}; to reset another local one, add --configured-database.",
            file=sys.stderr,
        )
        return 2
    is_sqlite = make_url(settings.database_url).get_backend_name() == "sqlite"
    if args.keep_sqlite_file and is_sqlite and SQLITE_FILE.exists():
        print(f"Kept {SQLITE_FILE.name} as it is; `make seed` resets it to the demo data")
        return 0
    try:
        seed_demo(settings)
    except (OperationalError, DatabaseUnavailable):
        if is_sqlite:
            raise
        print(DatabaseUnavailable(), file=sys.stderr)
        return 1
    print("Seeded 3 demo developers")
    return 0
