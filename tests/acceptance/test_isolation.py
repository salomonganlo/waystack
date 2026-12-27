"""One developer can never read or change another's data, on any route (#260).

**You added a route?** Add one line for it to `ROUTES`, keyed as FastAPI spells it:

- `Public("why")`: it answers without a signed-in developer, and here is why that is fine;
  `Public("why", AppMode.LOCAL)` if only that mode has it.
- `OwnData(...)`: it takes no ID of a developer's thing, and acts on the signed-in developer.
- `OwnedId(...)`: it takes such an ID, in its path, its query or its body.

The last two take what a *valid* request sends (`form=`, `json=` or `query=`): a refused one
would hide a missing ownership check. If the route changes something both developers have, send
values that would change the first one's too. Also say:

- an ID in the query or the body: write the table in place of a value, as in
  `json={"custom_skill_id": CustomSkill}`. One that names nothing of a developer's goes in
  `SHARED_IDS`. The tests can ask for this only when the field's name ends in `_id` or `_ids`:
  watch for an ID under any other name yourself;
- an ID in the path: it is known by its name (`PATH_IDS`). Give a new name, or one used for two
  tables, with `ids={"row_id": Table}`;
- `asks=True`: a valid request asks the AI or a search;
- `sessions=True`: it is about web sessions, so it is not found in local mode, and its page may
  lead to the sign-in service;
- `project=True`: send it about the roadmap ordered by product needs.

Every test below runs over the table, in local mode (developers of the profile picker) and on
the hosted site (accounts and web sessions). If a JSON answer has the `id` of something a developer
owns, also add the name it is under to `JSON_THINGS`. A new database table needs rows
of both developers: fill it in `tests/two_developers.py`.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any, NamedTuple, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlmodel import Session, SQLModel

from app.account_deletion import delete_developer
from app.api.v1.problems import API_PREFIX
from app.config import AppMode
from app.domain.budget import Budget
from app.domain.github_import import Repo
from app.domain.profile import Level
from app.main import create_app
from app.models import (
    AssistantApproval,
    CustomSkill,
    DomainExperience,
    EvidenceSubmission,
    GapAdjustment,
    PathVersion,
    ProfileSkill,
    Roadmap,
    Step,
    TargetCompany,
)
from app.web import get_github_client, get_link_reader, get_now, get_today
from tests.conftest import (
    FAKE_SESSION_KEY,
    TODAY,
    CsrfTestClient,
    FakeGitHub,
    database_at_head,
    isolated_settings,
)
from tests.databases import TestRun
from tests.hosted import FakeSignInService, hosted_app, hosted_browser
from tests.two_developers import (
    FASTAPI,
    HOSTED_TABLES,
    MODELS,
    PYTHON,
    SHARED_TABLES,
    Answers,
    Outside,
    Rows,
    SignedIn,
    dump,
    engine_of,
    restore,
    rows_of,
    sign_up,
)

# --- Every route, and how it is tested -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Public:
    """A route that answers anyone; `only` in one mode, if the other does not have it."""

    reason: str
    only: AppMode | None = None


@dataclass(frozen=True, slots=True)
class OwnData:
    """A route that acts on the signed-in developer, with a valid request for it."""

    form: Mapping[str, Any] | None = None
    json: Mapping[str, Any] | None = None
    query: Mapping[str, Any] | None = None
    project: bool = False
    asks: bool = False
    sessions: bool = False


@dataclass(frozen=True, slots=True)
class OwnedId(OwnData):
    """A route that takes the ID of something a developer owns."""

    ids: Mapping[str, type[SQLModel]] = field(default_factory=dict[str, type[SQLModel]])


PATH_IDS: dict[str, type[SQLModel]] = {
    "roadmap_id": Roadmap,
    "step_id": Step,
    "number": PathVersion,
    "adjustment_id": GapAdjustment,
    "company_id": TargetCompany,
    "profile_skill_id": ProfileSkill,
    "domain_id": DomainExperience,
    "assistant_id": AssistantApproval,
}
KNOWN_IDS = PATH_IDS | {"custom_skill_id": CustomSkill}  # also by their names in JSON
SHARED_IDS = {"skill_id", "template_id"}  # of the skill graph and the goal templates

GOAL = {"goal_text": "Become a data engineer"}
RATING = {"level": "Beginner", "years": 1}
EVIDENCE = {"text": "I built the checkpoint and tested that every part of it works."}
CHOSEN = [{"skill_id": PYTHON, "replace": True, **RATING}, {"name": "Zig", **RATING}]
DETECTED = {"key": "custom:Zig", "level": "Beginner", "years": "1", "selected": "custom:Zig"}
PICKER = "the profile picker: one person's own computer, where nobody has an account"
SIGN_IN = "signing in and out: it tells who someone is before there is a developer"
DOCS = "the API's documentation: it holds no developer's data"

ROUTES: dict[str, Public | OwnData] = {
    # The framework's own
    "GET /openapi.json": Public(DOCS, AppMode.LOCAL),
    "GET /docs": Public(DOCS, AppMode.LOCAL),
    "GET /docs/oauth2-redirect": Public(DOCS, AppMode.LOCAL),
    "GET /redoc": Public(DOCS, AppMode.LOCAL),
    "MOUNT /static": Public("stylesheets and scripts, the same for everyone"),
    # Pages: the picker, and signing in to the hosted site
    "GET /": Public("the picker in local mode; hosted, a page that names nobody"),
    "POST /developers": Public(PICKER, AppMode.LOCAL),
    "POST /developers/switch": Public(PICKER, AppMode.LOCAL),
    "POST /developers/{developer_id}/select": Public(PICKER, AppMode.LOCAL),
    "GET /auth/login": Public(SIGN_IN, AppMode.HOSTED),
    "GET /auth/callback": Public(SIGN_IN, AppMode.HOSTED),
    "POST /auth/logout": Public(SIGN_IN, AppMode.HOSTED),
    # Pages: the skill profile
    "GET /profile": OwnData(),
    "GET /profile/skill-options": OwnData(query={"q": "a"}),
    "POST /profile/preferred-model": OwnData(form={"preferred_model": MODELS[0].name}),
    "POST /profile/runway": OwnData(form={"duration": "6 months"}),
    "POST /profile/runway/confirm": OwnData(),
    "POST /profile/runway/clear": OwnData(),
    "POST /profile/skills": OwnData(form={"skill_id": PYTHON, **RATING}),
    "POST /profile/custom-skills": OwnData(form={"name": "Zig", **RATING}),
    "PUT /profile/skills/{row_id}": OwnedId(form=RATING, ids={"row_id": ProfileSkill}),
    "DELETE /profile/skills/{row_id}": OwnedId(ids={"row_id": ProfileSkill}),
    "POST /profile/domains": OwnData(form={"domain": "Health", "years": "2"}),
    "POST /profile/domains/{row_id}": OwnedId(
        form={"years": "9"}, ids={"row_id": DomainExperience}
    ),
    "POST /profile/domains/{row_id}/delete": OwnedId(ids={"row_id": DomainExperience}),
    "POST /profile/github-import": OwnData(form={"username": "octocat"}),
    "POST /profile/github-import/confirm-selected": OwnData(form=DETECTED),
    "GET /skill-map": OwnData(),
    # Pages: Your account
    "GET /account": OwnData(),
    "POST /account/sign-out-everywhere": OwnData(sessions=True),
    "GET /account/export": OwnData(),
    "POST /account/deletion": OwnData(form={"confirmation": "delete everything"}),
    # Pages: goals and roadmaps
    "GET /roadmaps/new": OwnData(),
    "POST /roadmaps": OwnData(form={"template_id": "data-engineer"}),
    "POST /roadmaps/questions": OwnData(form=GOAL, asks=True),
    "POST /roadmaps/free-text": OwnData(form=GOAL, asks=True),
    "GET /roadmaps/{roadmap_id}": OwnedId(),
    "POST /roadmaps/{roadmap_id}/activation": OwnedId(project=True),
    "POST /roadmaps/{roadmap_id}/buffer": OwnedId(form={"buffer_weeks": "3"}),
    "POST /roadmaps/{roadmap_id}/runway/confirm": OwnedId(),
    "POST /roadmaps/{roadmap_id}/market-minimum": OwnedId(form={"minimum": "11"}),
    "POST /roadmaps/{roadmap_id}/target-domain": OwnedId(form={"domain": "Health"}),
    "POST /roadmaps/{roadmap_id}/market": OwnedId(asks=True),
    "POST /roadmaps/{roadmap_id}/product-needs": OwnedId(project=True, asks=True),
    "POST /roadmaps/{roadmap_id}/description": OwnedId(form={"description": "Pay"}, project=True),
    "POST /roadmaps/{roadmap_id}/target-companies": OwnedId(form={"name": "Acme"}),
    "POST /roadmaps/{roadmap_id}/target-companies/{company_id}/delete": OwnedId(),
    # Pages: the gap, the path and progress
    "POST /roadmaps/{roadmap_id}/exclusions": OwnedId(form={"custom_skill_id": CustomSkill}),
    "POST /roadmaps/{roadmap_id}/additions": OwnedId(form={"name": "Zig", "level": "Expert"}),
    "POST /roadmaps/{roadmap_id}/adjustments/{adjustment_id}/delete": OwnedId(),
    "GET /roadmaps/{roadmap_id}/versions/{number}": OwnedId(),
    "POST /roadmaps/{roadmap_id}/versions/{number}/enrichment": OwnedId(asks=True),
    "POST /roadmaps/{roadmap_id}/steps/{step_id}/completion": OwnedId(),
    "POST /roadmaps/{roadmap_id}/steps/{step_id}/evidence": OwnedId(form=EVIDENCE, asks=True),
    # JSON API: the skill profile
    "GET /api/v1/session": Public("it names only the developer of the caller's own session"),
    "PUT /api/v1/session/developer": Public(PICKER, AppMode.LOCAL),
    "DELETE /api/v1/session/developer": Public(PICKER, AppMode.LOCAL),
    "GET /api/v1/developers": Public(PICKER, AppMode.LOCAL),
    "POST /api/v1/developers": Public(PICKER, AppMode.LOCAL),
    "GET /api/v1/header": OwnData(),
    "GET /api/v1/profile": OwnData(),
    "GET /api/v1/skills": OwnData(query={"q": "a"}),
    "GET /api/v1/skill-map": OwnData(),
    "POST /api/v1/profile/skills": OwnData(json={"skill_id": PYTHON, **RATING}),
    "POST /api/v1/profile/custom-skills": OwnData(json={"name": "Zig", **RATING}),
    "PUT /api/v1/profile/skills/{profile_skill_id}": OwnedId(json=RATING),
    "DELETE /api/v1/profile/skills/{profile_skill_id}": OwnedId(),
    "POST /api/v1/profile/github-import": OwnData(json={"username": "octocat"}),
    "POST /api/v1/profile/github-import/confirmations": OwnData(json={"skills": CHOSEN}),
    "GET /api/v1/profile/domains": OwnData(),
    "POST /api/v1/profile/domains": OwnData(json={"domain": "Health", "years": 2}),
    "PUT /api/v1/profile/domains/{domain_id}": OwnedId(json={"years": 9}),
    "DELETE /api/v1/profile/domains/{domain_id}": OwnedId(),
    "GET /api/v1/profile/runway": OwnData(),
    "PUT /api/v1/profile/runway": OwnData(json={"duration": "6 months"}),
    "POST /api/v1/profile/runway/confirmation": OwnData(),
    "DELETE /api/v1/profile/runway": OwnData(),
    "GET /api/v1/profile/preferred-model": OwnData(),
    "PUT /api/v1/profile/preferred-model": OwnData(json={"preferred_model": MODELS[0].name}),
    "GET /api/v1/profile/ai-allowance": OwnData(),
    # JSON API: Your account
    "GET /api/v1/account": OwnData(),
    "DELETE /api/v1/account/sessions": OwnData(sessions=True),
    "GET /api/v1/account/export": OwnData(),
    "GET /api/v1/account/assistants": OwnData(),
    "DELETE /api/v1/account/assistants/{assistant_id}": OwnedId(),
    "POST /api/v1/account/deletion": OwnData(json={"confirmation": "delete everything"}),
    # JSON API: goals and roadmaps
    "GET /api/v1/goal-templates": OwnData(),
    "GET /api/v1/known-domains": OwnData(),
    "GET /api/v1/roadmaps": OwnData(),
    "POST /api/v1/roadmaps": OwnData(json={"template_id": "data-engineer"}),
    "GET /api/v1/roadmaps/{roadmap_id}": OwnedId(),
    "POST /api/v1/goal-questions": OwnData(json={"template_id": "data-engineer"}, asks=True),
    "POST /api/v1/roadmaps/free-text": OwnData(json={"goal": "Learn data work"}, asks=True),
    "POST /api/v1/roadmaps/{roadmap_id}/activation": OwnedId(project=True),
    "GET /api/v1/roadmaps/{roadmap_id}/buffer": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/deadline": OwnedId(),
    "PUT /api/v1/roadmaps/{roadmap_id}/buffer": OwnedId(json={"weeks": 3}),
    "PUT /api/v1/roadmaps/{roadmap_id}/target-domain": OwnedId(json={"target_domain": "Health"}),
    # JSON API: market demand and product needs
    "GET /api/v1/roadmaps/{roadmap_id}/market": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/market": OwnedId(asks=True),
    "PUT /api/v1/roadmaps/{roadmap_id}/market/minimum": OwnedId(json={"posts": 11}),
    "GET /api/v1/roadmaps/{roadmap_id}/target-companies": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/target-companies": OwnedId(json={"name": "Acme"}),
    "DELETE /api/v1/roadmaps/{roadmap_id}/target-companies/{company_id}": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/product-needs": OwnedId(project=True),
    "POST /api/v1/roadmaps/{roadmap_id}/product-needs": OwnedId(project=True, asks=True),
    "PUT /api/v1/roadmaps/{roadmap_id}/product-needs/description": OwnedId(
        json={"description": "Pay"}, project=True
    ),
    # JSON API: the gap, the path and progress
    "GET /api/v1/roadmaps/{roadmap_id}/gap": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/gap/additions": OwnedId(
        json={"name": "Zig", "level": "Expert"}
    ),
    "POST /api/v1/roadmaps/{roadmap_id}/gap/exclusions": OwnedId(
        json={"custom_skill_id": CustomSkill}
    ),
    "DELETE /api/v1/roadmaps/{roadmap_id}/gap/adjustments/{adjustment_id}": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/path": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/path/enrichment": OwnedId(asks=True),
    "GET /api/v1/roadmaps/{roadmap_id}/path/versions/{number}": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/steps/{step_id}/completion": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/steps/{step_id}/evidence": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/steps/{step_id}/evidence": OwnedId(
        json=EVIDENCE, asks=True
    ),
}


def path_parameters(route: str) -> list[str]:
    return re.findall(r"{(\w+)", route)


def tables_in(sent: Any, name: str = "") -> Iterator[tuple[str, type[SQLModel]]]:
    """Each table written in place of an ID in what a request sends, by its field."""
    if isinstance(sent, type):
        yield name, sent
    elif isinstance(sent, Mapping):
        for key, value in cast(Mapping[str, Any], sent).items():
            yield from tables_in(value, key)
    elif isinstance(sent, list):
        for value in cast(list[Any], sent):
            yield from tables_in(value, name)


def filled(sent: Any, ids: Mapping[str, int], name: str = "", *, blank: bool = False) -> Any:
    """What a request sends, with `ids` in place of the tables; `blank`: all else is empty."""
    if isinstance(sent, type):
        return ids[name]
    if isinstance(sent, Mapping):
        items = cast(Mapping[str, Any], sent).items()
        return {key: filled(value, ids, key, blank=blank) for key, value in items}
    if isinstance(sent, list):
        return [filled(value, ids, name, blank=blank) for value in cast(list[Any], sent)]
    return "" if blank and sent is not None else sent


def path_tables(route: str) -> Mapping[str, type[SQLModel]]:
    how = ROUTES[route]
    return PATH_IDS | dict(how.ids) if isinstance(how, OwnedId) else PATH_IDS


def ids_taken(route: str) -> dict[str, type[SQLModel]]:
    """The table of each ID the route takes, by its path parameter or field."""
    how = cast(OwnData, ROUTES[route])
    named = path_tables(route)
    return {name: named[name] for name in path_parameters(route)} | dict(
        tables_in([how.query, how.form, how.json])
    )


def unknown_names(route: str) -> list[str]:
    """The path parameters no table is known for: `test_each_entry_fits_its_route` says so,
    and the other tests leave the route out."""
    return [name for name in path_parameters(route) if name not in path_tables(route)]


NOT_PUBLIC = [
    route for route, how in ROUTES.items() if isinstance(how, OwnData) and not unknown_names(route)
]
TAKES_AN_ID = [route for route in NOT_PUBLIC if ids_taken(route)]


# --- The two developers ----------------------------------------------------------------------


class World(NamedTuple):
    mode: AppMode
    first: SignedIn
    second: SignedIn
    nobody: CsrfTestClient
    engine: Engine
    before: Rows  # what the database holds when a test starts
    second_alone: Rows  # what it held before the first developer signed up
    second_cookies: httpx2.Cookies  # a deletion signs the second developer out

    def put_back(self) -> None:
        """Everything as it was when the test started."""
        restore(self.engine, self.before)
        self.second.client.cookies = self.second_cookies


@pytest.fixture(scope="module", params=AppMode)
def world_mode(request: pytest.FixtureRequest) -> AppMode:
    return request.param


@pytest.fixture(scope="module")
def world_database_url(
    world_mode: AppMode,
    tmp_path_factory: pytest.TempPathFactory,
    postgres_run: TestRun | None,
    migrated_template: str | None,
) -> Iterator[str]:
    """One database for all the tests of a mode: a test that changes it puts it back."""
    folder = tmp_path_factory.mktemp(world_mode)
    with database_at_head(folder, postgres_run, migrated_template) as url:
        yield url


@pytest.fixture(scope="module")
def shared_world(world_mode: AppMode, world_database_url: str) -> Iterator[World]:
    """The app with both developers: made once in each mode, as it takes most of the time."""
    service = FakeSignInService() if world_mode is AppMode.HOSTED else None
    with pytest.MonkeyPatch.context() as patch:
        for variable in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
            patch.delenv(variable, raising=False)  # `langsmith_isolation` starts later
        if service:
            # Making the data takes more AI requests than the hosted site allows in a minute, and
            # the invented models have no price: test_hosted_ai_budget.py is about the limits.
            patch.setattr("app.config.DECIDED", Budget())
            app, new_browser = hosted_app(world_database_url, service), hosted_browser
        else:
            settings = isolated_settings(
                database_url=world_database_url,
                session_secret=SecretStr(FAKE_SESSION_KEY),
                sentry_dsn=None,
                langsmith_tracing=False,
                ai_outage=False,
            )
            app, new_browser = create_app(settings), CsrfTestClient
        repo = Repo(
            name="a",
            pushed_at=datetime(2026, 1, 1, tzinfo=UTC),
            languages={"Zig": 9, "Python": 9},
            topics=(),
            files={},
        )
        app.dependency_overrides[get_github_client] = lambda: FakeGitHub([repo])
        app.dependency_overrides[get_link_reader] = lambda: None
        app.dependency_overrides[get_today] = lambda: TODAY - timedelta(days=30)
        started = datetime.now(UTC)  # a proof of who they are lasts for minutes only
        app.dependency_overrides[get_now] = lambda: started
        with new_browser(app) as nobody:
            browsers = new_browser(app), new_browser(app)
            for browser in browsers:
                browser.portal = nobody.portal  # one event loop, not a new one for each request
            second = sign_up(
                browsers[0],
                "BoOnly",
                Answers(
                    level=Level.INTERMEDIATE,
                    years=4,
                    runway="7 months",
                    model=MODELS[0],
                    spelling="Common LANG",
                ),
                service,
            )
            second_alone = dump(engine_of(nobody))
            first = sign_up(
                browsers[1],
                "AdaOnly",
                Answers(
                    level=Level.ADVANCED,
                    years=6,
                    runway="9 months",
                    model=MODELS[1],
                    spelling="cOmMoN lAnG",
                    known=(FASTAPI,),
                    path_changes=3,
                    domains=("Health",),
                    templates=("data-engineer",),
                ),
                service,
            )
            app.dependency_overrides[get_today] = lambda: TODAY
            engine = engine_of(nobody)
            before = dump(engine)
            cookies = httpx2.Cookies(second.client.cookies)
            yield World(world_mode, first, second, nobody, engine, before, second_alone, cookies)


@pytest.fixture
def world(shared_world: World) -> Iterator[World]:
    """Both developers, with their data as it was made. The AI and the web answer the second."""
    second = shared_world.second
    Outside.naming(second.marker, second.custom_skill).answer(second.client)
    yield shared_world
    if dump(shared_world.engine) != shared_world.before:
        shared_world.put_back()


def usable_ids(developer: SignedIn, route: str) -> dict[str, int]:
    """The developer's own IDs that make a valid request to the route."""
    project = cast(OwnData, ROUTES[route]).project
    roadmap = developer.project_roadmap if project else developer.role_roadmap
    return {name: developer.usable_id(table, roadmap) for name, table in ids_taken(route).items()}


def send(
    client: CsrfTestClient,
    route: str,
    ids: Mapping[str, int],
    how: OwnData | None = None,
    *,
    blank: bool = False,
    **options: Any,
) -> httpx2.Response:
    """The route's valid request (or the one `how` says) with these IDs; `blank` empties
    every other value it sends."""
    how = how or cast(OwnData, ROUTES[route])
    method, path = route.split(" ")
    return client.request(
        method,
        path.format(**ids),
        data=filled(how.form, ids, blank=blank),
        json=filled(how.json, ids, blank=blank),
        params=filled(how.query, ids, blank=blank),
        **options,
    )


def everything_in(response: httpx2.Response) -> str:
    """The text and headers of the answer and of the redirects before it."""
    answers = [*response.history, response]
    return "\n".join(f"{answer.headers}\n{answer.text}" for answer in answers)


LINKS = [
    (re.compile(re.sub(r"{(\w+)}", r"(?P<\1>\\d+)", route.split(" ")[1])), ids_taken(route))
    for route in TAKES_AN_ID
    if path_parameters(route)
]
"""The address of each thing a developer owns, with the table of each ID in it."""
JSON_THINGS: dict[str, type[SQLModel]] = {
    "roadmaps": Roadmap,
    "active_roadmap": Roadmap,
    "steps": Step,
    "evidence": EvidenceSubmission,
    "adjustments": GapAdjustment,
    "target-companies": TargetCompany,
    "target_companies": TargetCompany,
    "skills": ProfileSkill,
    "profile_skill": ProfileSkill,
    "domains": DomainExperience,
    "assistants": AssistantApproval,
}
"""What the JSON API has the `id` of: the table, by the field that holds the thing or the list
of them. For a whole answer, that is the last word of its address."""


def ids_in_json(value: Any, name: str = "") -> Iterator[tuple[type[SQLModel], Any]]:
    """The IDs of owned things in the part of a JSON answer called `name`, as far as the names
    tell."""
    if isinstance(value, list):
        for item in cast(list[Any], value):
            assert name not in JSON_THINGS or isinstance(item, dict), (
                f'the JSON list "{name}" holds {item!r}, not things with an id as JSON_THINGS'
                " says: give the new field another name, or make JSON_THINGS tell them apart"
            )
            yield from ids_in_json(item, name)
    elif isinstance(value, dict):
        if name in JSON_THINGS and "id" in value:
            yield JSON_THINGS[name], value["id"]
        for key, inner in cast(dict[str, Any], value).items():
            for known, table in KNOWN_IDS.items():
                if known.endswith("_id") and key.endswith(known):
                    yield table, inner
            yield from ids_in_json(inner, key)


def ids_shown(answer: httpx2.Response) -> set[tuple[type[SQLModel], int]]:
    """The IDs of owned things the answer links to or, in JSON, names."""
    text = everything_in(answer)
    shown = {
        (tables[name], int(shown_id))
        for link, tables in LINKS
        for match in link.finditer(text)
        for name, shown_id in match.groupdict().items()
    }
    if answer.content and "json" in answer.headers.get("Content-Type", ""):
        address = re.findall(r"[a-z][a-z-]*", answer.url.path)
        shown |= {
            (table, found) for table, found in ids_in_json(answer.json(), address[-1]) if found
        }
    return shown


def assert_first_unseen(world: World, answer: httpx2.Response, asked: str = "") -> None:
    """Neither the answer nor what was `asked` of the AI and the searches holds a text of the
    first developer, nor their spelling of a custom skill that both have; and the answer names
    nothing of theirs by its ID."""
    seen = everything_in(answer) + asked
    assert world.first.marker.casefold() not in seen.casefold()
    assert world.first.spelling not in seen
    shown = ids_shown(answer)
    theirs = {
        (table, i)
        for table in {table for table, _ in shown}
        for i in set(world.first.ids(table)) - set(world.second.ids(table))
    }
    assert not shown & theirs


def assert_first_untouched(world: World) -> None:
    """Every row of the first developer is as it was, none is new and none is gone; and so is
    every row that belongs to nobody."""
    after = dump(world.engine)
    assert rows_of(world.first, after) == rows_of(world.first, world.before)
    for table in SHARED_TABLES:
        assert [row for row in world.before[table] if row not in after[table]] == []


# --- The table is complete -------------------------------------------------------------------


def app_routes(app: FastAPI) -> set[str]:
    """Every route the app serves, as `ROUTES` spells it."""
    return {
        f"{method} {route.path}"
        for route in iter_route_contexts(app.routes)
        for method in (route.methods or {"MOUNT"}) - {"HEAD"}
    }


@cache
def local_app() -> FastAPI:
    """The local app: the hosted one has no OpenAPI document."""
    return create_app(isolated_settings(session_secret=SecretStr(FAKE_SESSION_KEY)))


def field_names(schema: Any, components: Mapping[str, Any], seen: frozenset[str]) -> Iterator[str]:
    """Every field of a body, the nested ones too, as the OpenAPI document describes it."""
    if isinstance(schema, list):
        for part in cast(list[Any], schema):
            yield from field_names(part, components, seen)
    elif isinstance(schema, dict):
        described = cast(dict[str, Any], schema)
        name = str(described.get("$ref", "")).rpartition("/")[2]
        if name and name not in seen:
            yield from field_names(components[name], components, seen | {name})
        fields = cast(dict[str, Any], described.get("properties", {}))
        yield from fields
        inner = [described.get(key) for key in ("items", "anyOf", "oneOf", "allOf")]
        yield from field_names([*fields.values(), *inner], components, seen)


def id_fields(route: str) -> dict[str, str]:
    """The IDs the served route takes outside its path, apart from the shared ones: where each
    goes (`query`, `form` or `json`), by its name."""
    method, path = route.split(" ")
    document = local_app().openapi()
    operation = document["paths"].get(path, {}).get(method.lower(), {})
    components = document["components"]["schemas"]
    found = {p["name"]: "query" for p in operation.get("parameters", []) if p["in"] == "query"}
    for content_type, body in operation.get("requestBody", {}).get("content", {}).items():
        where = "json" if "json" in content_type else "form"
        found |= dict.fromkeys(field_names(body["schema"], components, frozenset()), where)
    return {
        name: where
        for name, where in found.items()
        if name.endswith(("_id", "_ids")) and name not in SHARED_IDS
    }


def suggested_line(route: str) -> str:
    """The line to add to `ROUTES` for a route, as far as the route itself tells."""
    tables = {name: KNOWN_IDS.get(name, SQLModel) for name in id_fields(route)}

    def written(names: Iterable[str]) -> str:
        spelled = [f'"{n}": {tables[n].__name__.replace("SQLModel", "ItsTable")}' for n in names]
        return "{" + ", ".join(spelled) + "}"

    sent = [
        f"{where}={written(name for name, at in id_fields(route).items() if at == where)}"
        for where in ("query", "form", "json")
        if where in id_fields(route).values()
    ]
    new = [name for name in path_parameters(route) if name not in PATH_IDS]
    if new:
        tables |= dict.fromkeys(new, SQLModel)
        sent.append(f"ids={written(new)}")
    kind = "OwnedId" if sent or path_parameters(route) else "OwnData"
    return f'    "{route}": {kind}({", ".join(sent)}),'


@pytest.mark.parametrize("mode", AppMode)
def test_every_route_says_how_it_keeps_developers_apart(mode: AppMode) -> None:
    hosted = mode is AppMode.HOSTED
    served = app_routes(hosted_app("sqlite://", FakeSignInService()) if hosted else local_app())
    expected = {
        route
        for route, how in ROUTES.items()
        if not isinstance(how, Public) or how.only in (None, mode)
    }

    missing = [suggested_line(route) for route in sorted(served - expected)]
    assert not missing, (
        "These routes do not say how they keep one developer's data from another. Add a line"
        " for each to ROUTES in tests/acceptance/test_isolation.py, with a valid request (the"
        " top of that file says what to write). To start from:\n" + "\n".join(missing)
    )
    gone = sorted(expected - served)
    assert not gone, f"Remove from ROUTES, or say in which mode: not served in {mode} mode: {gone}"


@pytest.mark.parametrize("route", ROUTES)
def test_each_entry_fits_its_route(route: str) -> None:
    how = ROUTES[route]
    if isinstance(how, Public):
        assert how.reason
        return
    if unknown := unknown_names(route):
        pytest.fail(f"{route}: say which table {unknown} name, in PATH_IDS or with ids=")
    taken = ids_taken(route)
    if unsaid := {name: where for name, where in id_fields(route).items() if name not in taken}:
        pytest.fail(
            f"{route}: it takes {unsaid}. Write the table of each in the entry, as in"
            ' json={"custom_skill_id": CustomSkill}, or add it to SHARED_IDS if it names'
            " nothing of a developer's"
        )
    assert isinstance(how, OwnedId) == bool(taken), (
        f"{route}: OwnedId is for a route that takes an ID, OwnData for one that takes none"
    )


def test_both_developers_have_rows_in_every_table(world: World) -> None:
    """Else a leak from an empty table would go unseen."""
    for developer in (world.first, world.second):
        empty = {name for name, rows in rows_of(developer, world.before).items() if not rows}
        expected = SHARED_TABLES | (HOSTED_TABLES if world.mode is AppMode.LOCAL else set())
        assert empty == expected, f"fill {empty ^ expected} in tests/two_developers.py"


# --- One developer never reaches another's data ----------------------------------------------

UNKNOWN_ID = 999_999
HTMX = {"HX-Request": "true"}


@pytest.mark.parametrize("route", TAKES_AN_ID)
def test_anothers_id_answers_as_an_id_that_does_not_exist(world: World, route: str) -> None:
    """Each ID of the first developer, mixed with the second's own and with the first one's
    others; then the last of each from HTMX, and with nothing else valid: whose it is, is
    checked first."""
    taken = ids_taken(route)
    own = usable_ids(world.second, route)
    theirs = {
        name: [i for i in world.first.ids(table) if i not in world.second.ids(table)]
        for name, table in taken.items()
    }
    assert all(theirs.values()), f"the first developer has nothing to try: {theirs}"
    asked = Outside.naming(world.second.marker, world.second.custom_skill)
    asked.answer(world.second.client)
    latest = {name: ids[-1:] for name, ids in theirs.items()}
    variants: list[tuple[dict[str, list[int]], dict[str, Any]]] = [
        (theirs, {}),
        (latest, {"blank": True}),
        *([] if API_PREFIX in route else [(latest, {"headers": HTMX})]),
    ]
    for tried, options in variants:
        unknown_answers: dict[tuple[str, ...], httpx2.Response] = {}
        attempts: list[dict[str, int]] = []
        last_of_theirs = {name: ids[-1] for name, ids in tried.items()}
        for field_name, tried_id in ((name, i) for name, ids in tried.items() for i in ids):
            alone, among_theirs = (
                own | {field_name: tried_id},
                last_of_theirs | {field_name: tried_id},
            )
            attempts.extend(ids for ids in (alone, among_theirs) if ids not in attempts)
        for ids in attempts:
            foreign = tuple(name for name in taken if ids[name] != own[name])
            if foreign not in unknown_answers:
                unknown = send(
                    world.second.client, route, own | dict.fromkeys(foreign, UNKNOWN_ID), **options
                )
                # A JSON body is checked before the route runs, whatever the ID
                refused_first = "blank" in options and API_PREFIX in route
                in_path = set(foreign) & set(path_parameters(route))
                allowed = {404} if in_path and not refused_first else {404, 422}
                assert unknown.status_code in allowed
                assert_first_unseen(world, unknown)
                unknown_answers[foreign] = unknown
            unknown = unknown_answers[foreign]

            answer = send(world.second.client, route, ids, **options)

            assert (answer.status_code, answer.text) == (unknown.status_code, unknown.text), ids
            assert world.first.marker.casefold() not in everything_in(answer).casefold()
    assert_first_untouched(world)
    assert not asked.was_sent(), "a refused request asked the AI or a search"


@pytest.mark.parametrize("route", NOT_PUBLIC)
def test_a_valid_request_neither_shows_nor_changes_anothers_data(world: World, route: str) -> None:
    """The second developer's own requests succeed; the first one's data reaches neither the
    answer nor what the AI and the searches are asked."""
    second, how = world.second, cast(OwnData, ROUTES[route])
    for headers in [{}] if API_PREFIX in route else [{}, HTMX]:
        world.put_back()
        asked = Outside.naming(second.marker, second.custom_skill)
        asked.answer(second.client)

        answer = send(
            second.client,
            route,
            usable_ids(second, route),
            headers=headers,
            follow_redirects=not how.sessions,  # the sign-in service is another site
        )

        if how.sessions and world.mode is AppMode.LOCAL:
            assert answer.status_code == 404
        else:
            assert answer.status_code < 400, f"not a valid request: {answer.text}"
        assert bool(asked.was_sent()) == how.asks, (
            f"{route}: asks=True is for a route whose valid request asks the AI or a search,"
            " and this one must really ask"
        )
        assert_first_unseen(world, answer, asked.was_sent())
        assert_first_untouched(world)
        charged = _paid_since(world)
        assert charged <= {second.id}, "a paid call of theirs is charged to someone else, or nobody"
        assert bool(charged) == bool(asked.model.received)


def _paid_since(world: World) -> set[int | None]:
    """Whom the ledger charges for the calls made since the test began."""
    known = {row["id"] for row in world.before["paid_call"]}
    rows = dump(world.engine)["paid_call"]
    return {row["developer_id"] for row in rows if row["id"] not in known}


def test_a_developer_with_the_same_skills_and_goals_changes_nothing_of_another(
    world: World,
) -> None:
    """All the first developer did to have data left the second's as it was."""
    assert rows_of(world.second, world.before) == rows_of(world.second, world.second_alone)


def test_the_two_developers_differ_where_one_could_be_written_over_the_other(world: World) -> None:
    """What the faults of the tests above need to show."""
    first, second = world.first, world.second
    for developer, rating in ((first, (Level.ADVANCED, 6)), (second, (Level.INTERMEDIATE, 4))):
        skills = rows_of(developer, world.before)["profileskill"]
        assert [(s["level"], s["years"]) for s in skills if s["skill_id"] == PYTHON] == [rating]
    step_id = second.usable_id(Step, second.role_roadmap)
    step = next(row for row in world.before["step"] if row["id"] == step_id)
    level = next(
        row["level"]
        for row in rows_of(first, world.before)["profileskill"]
        if row["skill_id"] == step["skill_id"]
    )
    assert level.rank < step["target_level"].rank, "completing it must raise nobody else's level"
    assert max(first.ids(PathVersion)) > max(second.ids(PathVersion)) + 1, "a re-plan adds one"


@pytest.mark.parametrize("page", ["/profile", "/roadmaps/{}", "/api/v1/roadmaps/{}/path"])
def test_each_developer_does_see_their_own_texts(world: World, page: str) -> None:
    """The marker and the spelling the tests above look for are really shown."""
    for developer in (world.first, world.second):
        shown = developer.client.get(page.format(developer.role_roadmap)).text
        assert developer.marker in shown
        assert developer.spelling in shown


@pytest.mark.parametrize("route", NOT_PUBLIC)
def test_without_a_signed_in_developer_the_route_refuses(world: World, route: str) -> None:
    answer = send(world.nobody, route, usable_ids(world.first, route), follow_redirects=False)

    if API_PREFIX in route:
        assert answer.status_code == 401
    else:
        assert (answer.status_code, answer.headers["Location"]) == (303, "/")
    assert world.first.marker.casefold() not in everything_in(answer).casefold()
    assert dump(world.engine) == world.before


ASKS = [route for route in NOT_PUBLIC if cast(OwnData, ROUTES[route]).asks]


@pytest.mark.parametrize("route", ASKS)
def test_a_session_does_not_pay_for_a_request_that_brings_a_token(world: World, route: str) -> None:
    """The `Authorization` header alone says who asks, and no token is accepted yet."""
    second = world.second
    asked = Outside.naming(second.marker, second.custom_skill)
    asked.answer(second.client)

    answer = send(
        second.client,
        route,
        usable_ids(second, route),
        headers={"Authorization": "Bearer test-token"},
        follow_redirects=False,
    )

    assert answer.status_code == (401 if API_PREFIX in route else 303)
    assert not asked.was_sent()
    assert dump(world.engine) == world.before


# --- Downloading and deleting (#262) ---------------------------------------------------------


def _texts(value: object) -> Iterator[str]:
    """Every text in a stored value, inside JSON too."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for part in cast(Mapping[str, object], value).values():
            yield from _texts(part)
    elif isinstance(value, list | tuple):
        for part in cast(list[object], value):
            yield from _texts(part)


def test_the_download_holds_every_text_of_the_developer(world: World) -> None:
    """Whatever column it is in: a new one that `app/data_export.py` leaves out fails here."""
    second = world.second
    file = second.client.get("/account/export").json()
    exported = {text.casefold() for text in _texts(file)}

    stored = {
        (table, column, text)
        for table, rows in rows_of(second, world.before).items()
        for row in rows
        for column, value in row.items()
        for text in _texts(value)
        if second.marker.casefold() in text.casefold() and column != "name_key"
    }
    assert len(stored) > 20
    assert {found for found in stored if found[2].casefold() not in exported} == set()
    versions = [len(roadmap["path_versions"]) for roadmap in file["roadmaps"]]
    assert sum(versions) == len(rows_of(second, world.before)["path_version"])
    evidence = [len(roadmap["evidence"]) for roadmap in file["roadmaps"]]
    assert sum(evidence) == len(rows_of(second, world.before)["evidence_submission"])


class _Asked(list[Any]):
    """What a fake was asked; `then` runs at the first question, before its answer."""

    def __init__(self, then: Callable[[], object]) -> None:
        super().__init__()
        self._then = [then]

    def append(self, asked: Any) -> None:
        super().append(asked)
        while self._then:
            self._then.pop()()

    def extend(self, asked: Iterable[Any]) -> None:
        for one in asked:
            self.append(one)


@pytest.mark.parametrize("route", ASKS)
def test_a_developer_deleted_while_the_ai_answers_leaves_nothing(world: World, route: str) -> None:
    """The answer comes back to nobody: nothing of it is stored, and the request is answered
    as signed out, or with its result, never as a server error."""
    second = world.second

    def delete() -> None:
        with Session(world.engine) as session:
            delete_developer(session, second.id, None, now=datetime.now(UTC))

    asked = Outside.naming(second.marker, second.custom_skill)
    # One hook for the three: whichever is asked first.
    once = _Asked(delete)
    asked.model.received = asked.resources.queries = once
    asked.market.searches = cast(Any, once)
    asked.answer(second.client)

    answer = send(second.client, route, usable_ids(second, route), follow_redirects=False)

    assert once, "nothing was asked"
    assert answer.status_code < 500, answer.text
    assert world.first.marker.casefold() not in everything_in(answer).casefold()
    after = dump(world.engine)
    assert not any(rows_of(second, after).values())
    assert after["developer"] == rows_of(world.first, after)["developer"]
    for table, rows in after.items():
        if table not in SHARED_TABLES | {"paid_call"}:
            assert rows == rows_of(world.first, after)[table], f"left in {table}"
            assert rows == rows_of(world.first, world.before)[table]


# --- The same custom skill, named for the second developer -----------------------------------


@pytest.mark.parametrize(
    ("route", "body"),
    [
        # The second developer types the name in their own spelling
        ("POST /profile/custom-skills", {"name": "adaonly lang", **RATING}),
        ("POST /api/v1/profile/custom-skills", {"name": "adaonly lang", **RATING}),
        (
            "POST /profile/github-import/confirm-selected",
            DETECTED | {"key": "custom:adaonly lang", "selected": "custom:adaonly lang"},
        ),
        (
            "POST /api/v1/profile/github-import/confirmations",
            {"skills": [{"name": "adaonly lang", **RATING}]},
        ),
        ("POST /roadmaps/{roadmap_id}/additions", {"name": "adaonly lang", "level": "Expert"}),
        (
            "POST /api/v1/roadmaps/{roadmap_id}/gap/additions",
            {"name": "adaonly lang", "level": "Expert"},
        ),
        # The AI or a job post names it
        ("POST /roadmaps/free-text", GOAL),
        ("POST /roadmaps/{roadmap_id}/market", None),
        ("POST /api/v1/roadmaps/{roadmap_id}/market", None),
        ("POST /roadmaps/{roadmap_id}/product-needs", None),
        ("POST /api/v1/roadmaps/{roadmap_id}/product-needs", None),
    ],
)
def test_a_custom_skill_never_shows_anothers_spelling(
    world: World, route: str, body: Mapping[str, Any] | None
) -> None:
    second = world.second
    Outside.naming(second.marker, "adaonly lang").answer(second.client)
    valid = cast(OwnData, ROUTES[route])
    how = replace(valid, json=body) if valid.json else replace(valid, form=body)

    answer = send(second.client, route, usable_ids(second, route), how)

    assert answer.status_code < 400, f"not a valid request: {answer.text}"
    assert world.first.custom_skill not in everything_in(answer)
    assert_first_untouched(world)
