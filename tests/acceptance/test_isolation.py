"""One developer can never read or change another's data, on any route (#260).

**You added a route?** Add one line for it to `ROUTES`, keyed as FastAPI spells it:

- `Public("why")`: it answers without a signed-in developer, and here is why that is fine.
- `OwnData(...)`: it takes no ID of a developer's thing, and acts on the signed-in developer.
- `OwnedId(...)`: it takes such an ID, in its path or its body.

The last two take what a *valid* request sends (`form=`, `json=` or `query=`): a refused one
would hide a missing ownership check. Where a body field is an ID, write the table instead of a
value: `json={"custom_skill_id": CustomSkill}`. The IDs in the path are known by their names
(`PATH_IDS`): a new name, or one used for two tables, is given with `ids={"row_id": Table}`.
`project=True` sends the request about a roadmap ordered by product needs.

Nothing else is to do: every test below runs over the table. A new database table needs rows
of both developers: fill it in `tests/two_developers.py`.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import product
from typing import Any, NamedTuple, cast

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from pydantic import SecretStr
from sqlalchemy import Engine
from sqlmodel import SQLModel

from app.api.v1.problems import API_PREFIX
from app.domain.github_import import Repo
from app.main import create_app
from app.models import (
    CustomSkill,
    DomainExperience,
    GapAdjustment,
    PathVersion,
    ProfileSkill,
    Roadmap,
    Step,
    TargetCompany,
)
from app.web import get_github_client, get_link_reader, get_today
from tests.conftest import (
    FAKE_SESSION_KEY,
    TODAY,
    CsrfTestClient,
    FakeGitHub,
    isolated_settings,
)
from tests.two_developers import (
    FASTAPI,
    SHARED_TABLES,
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
    """A route that answers anyone."""

    reason: str


@dataclass(frozen=True, slots=True)
class OwnData:
    """A route that acts on the signed-in developer, with a valid request for it."""

    form: Mapping[str, Any] | None = None
    json: Mapping[str, Any] | None = None
    query: Mapping[str, str] | None = None
    project: bool = False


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
}

RATING = {"level": "Beginner", "years": 1}
EVIDENCE = {"text": "I built the checkpoint and tested that every part of it works."}
DETECTED = {"key": "custom:Zig", "level": "Beginner", "years": "1", "selected": "custom:Zig"}
PICKER = "the profile picker: it lists every developer until accounts replace it (#260, part E)"
DOCS = "the API's documentation: it holds no developer's data"

ROUTES: dict[str, Public | OwnData] = {
    # The framework's own
    "GET /openapi.json": Public(DOCS),
    "GET /docs": Public(DOCS),
    "GET /docs/oauth2-redirect": Public(DOCS),
    "GET /redoc": Public(DOCS),
    "MOUNT /static": Public("stylesheets and scripts, the same for everyone"),
    # Pages: the picker
    "GET /": Public(PICKER),
    "POST /developers": Public(PICKER),
    "POST /developers/switch": Public("it signs out: there is nothing to refuse"),
    "POST /developers/{developer_id}/select": Public(PICKER),
    # Pages: the skill profile
    "GET /profile": OwnData(),
    "GET /profile/skill-options": OwnData(query={"q": "a"}),
    "POST /profile/preferred-model": OwnData(form={"preferred_model": ""}),
    "POST /profile/runway": OwnData(form={"duration": "6 months"}),
    "POST /profile/runway/confirm": OwnData(),
    "POST /profile/runway/clear": OwnData(),
    "POST /profile/skills": OwnData(form={"skill_id": FASTAPI, **RATING}),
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
    # Pages: goals and roadmaps
    "GET /roadmaps/new": OwnData(),
    "POST /roadmaps": OwnData(form={"template_id": "data-engineer"}),
    "POST /roadmaps/questions": OwnData(form={"goal_text": "Become a data engineer"}),
    "POST /roadmaps/free-text": OwnData(form={"goal_text": "Become a data engineer"}),
    "GET /roadmaps/{roadmap_id}": OwnedId(),
    "POST /roadmaps/{roadmap_id}/activation": OwnedId(project=True),
    "POST /roadmaps/{roadmap_id}/buffer": OwnedId(form={"buffer_weeks": "3"}),
    "POST /roadmaps/{roadmap_id}/runway/confirm": OwnedId(),
    "POST /roadmaps/{roadmap_id}/market-minimum": OwnedId(form={"minimum": "11"}),
    "POST /roadmaps/{roadmap_id}/target-domain": OwnedId(form={"domain": "Health"}),
    "POST /roadmaps/{roadmap_id}/market": OwnedId(),
    "POST /roadmaps/{roadmap_id}/product-needs": OwnedId(project=True),
    "POST /roadmaps/{roadmap_id}/description": OwnedId(form={"description": "Pay"}, project=True),
    "POST /roadmaps/{roadmap_id}/target-companies": OwnedId(form={"name": "Acme"}),
    "POST /roadmaps/{roadmap_id}/target-companies/{company_id}/delete": OwnedId(),
    # Pages: the gap, the path and progress
    "POST /roadmaps/{roadmap_id}/exclusions": OwnedId(form={"custom_skill_id": CustomSkill}),
    "POST /roadmaps/{roadmap_id}/additions": OwnedId(form={"name": "Zig", "level": "Expert"}),
    "POST /roadmaps/{roadmap_id}/adjustments/{adjustment_id}/delete": OwnedId(),
    "GET /roadmaps/{roadmap_id}/versions/{number}": OwnedId(),
    "POST /roadmaps/{roadmap_id}/versions/{number}/enrichment": OwnedId(),
    "POST /roadmaps/{roadmap_id}/steps/{step_id}/completion": OwnedId(),
    "POST /roadmaps/{roadmap_id}/steps/{step_id}/evidence": OwnedId(form=EVIDENCE),
    # JSON API: the skill profile
    "GET /api/v1/profile": OwnData(),
    "GET /api/v1/skills": OwnData(query={"q": "a"}),
    "POST /api/v1/profile/skills": OwnData(json={"skill_id": FASTAPI, **RATING}),
    "POST /api/v1/profile/custom-skills": OwnData(json={"name": "Zig", **RATING}),
    "PUT /api/v1/profile/skills/{profile_skill_id}": OwnedId(json=RATING),
    "DELETE /api/v1/profile/skills/{profile_skill_id}": OwnedId(),
    # JSON API: goals and roadmaps
    "GET /api/v1/goal-templates": OwnData(),
    "GET /api/v1/roadmaps": OwnData(),
    "POST /api/v1/roadmaps": OwnData(json={"template_id": "data-engineer"}),
    "GET /api/v1/roadmaps/{roadmap_id}": OwnedId(),
    # JSON API: the gap, the path and progress
    "GET /api/v1/roadmaps/{roadmap_id}/gap": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/path": OwnedId(),
    "GET /api/v1/roadmaps/{roadmap_id}/path/versions/{number}": OwnedId(),
    "POST /api/v1/roadmaps/{roadmap_id}/steps/{step_id}/completion": OwnedId(),
}

NOT_PUBLIC = [route for route, how in ROUTES.items() if isinstance(how, OwnData)]
TAKES_AN_ID = [route for route, how in ROUTES.items() if isinstance(how, OwnedId)]


def path_parameters(route: str) -> list[str]:
    return re.findall(r"{(\w+)", route)


def ids_taken(route: str) -> dict[str, type[SQLModel]]:
    """The table of each ID the route takes, by the name of its path parameter or body field."""
    how = cast(OwnData, ROUTES[route])
    body = {**(how.form or {}), **(how.json or {})}
    path = PATH_IDS | (dict(how.ids) if isinstance(how, OwnedId) else {})
    return {name: path[name] for name in path_parameters(route)} | {
        name: value for name, value in body.items() if isinstance(value, type)
    }


# --- The two developers ----------------------------------------------------------------------


class World(NamedTuple):
    first: SignedIn
    second: SignedIn
    nobody: CsrfTestClient
    engine: Engine
    before: Rows  # what the database holds when a test starts


@pytest.fixture(scope="module")
def shared_world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The app with both developers: made once, as it takes most of the time."""
    with pytest.MonkeyPatch.context() as patch:
        for variable in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
            patch.delenv(variable, raising=False)  # `langsmith_isolation` starts later
        database = tmp_path_factory.mktemp("isolation") / "test.db"
        app = create_app(
            isolated_settings(
                database_url=f"sqlite:///{database}",
                session_secret=SecretStr(FAKE_SESSION_KEY),
                sentry_dsn=None,
                langsmith_tracing=False,
                ai_outage=False,
            )
        )
        repo = Repo(
            name="a",
            pushed_at=datetime(2026, 1, 1, tzinfo=UTC),
            languages={"Zig": 9},
            topics=(),
            files={},
        )
        app.dependency_overrides[get_github_client] = lambda: FakeGitHub([repo])
        app.dependency_overrides[get_link_reader] = lambda: None
        app.dependency_overrides[get_today] = lambda: TODAY
        with CsrfTestClient(app) as nobody:
            second = sign_up(CsrfTestClient(app), "BoOnly", versions=1)
            fewer = second.usable_id(PathVersion, second.role_roadmap)
            first = sign_up(CsrfTestClient(app), "AdaOnly", versions=fewer + 1)
            engine = engine_of(nobody)
            yield World(first, second, nobody, engine, dump(engine))


@pytest.fixture
def world(shared_world: World) -> Iterator[World]:
    """Both developers, with their data as it was made. The AI and the web answer the second."""
    second = shared_world.second
    Outside.naming(second.marker, second.custom_skill).answer(second.client)
    yield shared_world
    if dump(shared_world.engine) != shared_world.before:
        restore(shared_world.engine, shared_world.before)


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
    **kw: Any,
) -> httpx2.Response:
    """The route's valid request (or the one `how` says) with these IDs."""
    how = how or cast(OwnData, ROUTES[route])
    method, path = route.split(" ")
    names = path_parameters(route)
    url = path.format(**{name: ids[name] for name in names})

    def with_ids(body: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if body is None:
            return None
        return {**body, **{name: ids[name] for name in ids if name not in names}}

    return client.request(
        method, url, data=with_ids(how.form), json=with_ids(how.json), params=how.query, **kw
    )


def everything_in(response: httpx2.Response) -> str:
    """The text and headers of the answer and of the redirects before it."""
    answers = [*response.history, response]
    return "\n".join(f"{answer.headers}\n{answer.text}" for answer in answers)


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


def test_every_route_says_how_it_keeps_developers_apart() -> None:
    served = app_routes(create_app(isolated_settings(session_secret=SecretStr(FAKE_SESSION_KEY))))

    missing = [
        f'    "{route}": {"OwnedId" if path_parameters(route) else "OwnData"}(),'
        for route in sorted(served - ROUTES.keys())
    ]
    assert not missing, (
        "These routes do not say how they keep one developer's data from another. Add a line"
        " for each to ROUTES in tests/acceptance/test_isolation.py (the top of that file says"
        " what to write), for example:\n" + "\n".join(missing)
    )
    assert not (gone := sorted(ROUTES.keys() - served)), f"Remove from ROUTES, not served: {gone}"


@pytest.mark.parametrize("route", ROUTES)
def test_each_entry_fits_its_route(route: str) -> None:
    how = ROUTES[route]
    if isinstance(how, Public):
        assert how.reason
        return
    named = PATH_IDS.keys() | (how.ids.keys() if isinstance(how, OwnedId) else set())
    unknown = [name for name in path_parameters(route) if name not in named]
    assert not unknown, f"{route}: say which table {unknown} name, in PATH_IDS or with ids="
    assert isinstance(how, OwnedId) == bool(ids_taken(route)), (
        f"{route}: OwnedId is for a route that takes an ID, OwnData for one that takes none"
    )


def test_both_developers_have_rows_in_every_table(world: World) -> None:
    """Else a leak from an empty table would go unseen."""
    for developer in (world.first, world.second):
        empty = {name for name, rows in rows_of(developer, world.before).items() if not rows}
        assert empty == SHARED_TABLES, f"fill {empty ^ SHARED_TABLES} in tests/two_developers.py"


# --- One developer never reaches another's data ----------------------------------------------

UNKNOWN_ID = 999_999


@pytest.mark.parametrize("route", TAKES_AN_ID)
def test_anothers_id_answers_as_an_id_that_does_not_exist(world: World, route: str) -> None:
    """Each ID of the first developer, alone and mixed with the second's own."""
    taken = ids_taken(route)
    own = usable_ids(world.second, route)
    theirs = {
        name: [i for i in world.first.ids(table) if i not in world.second.ids(table)]
        for name, table in taken.items()
    }
    assert all(theirs.values()), f"the first developer has nothing to try: {theirs}"
    answers_to_unknown: dict[tuple[str, ...], httpx2.Response] = {}

    for values in product(*([own[name], *theirs[name]] for name in taken)):
        ids = dict(zip(taken, values, strict=True))
        foreign = tuple(name for name in taken if ids[name] != own[name])
        if not foreign:
            continue
        if foreign not in answers_to_unknown:
            answers_to_unknown[foreign] = send(
                world.second.client, route, own | dict.fromkeys(foreign, UNKNOWN_ID)
            )
        unknown = answers_to_unknown[foreign]
        in_path = set(foreign) & set(path_parameters(route))
        assert unknown.status_code == 404 or (not in_path and unknown.status_code == 422)

        answer = send(world.second.client, route, ids)

        assert (answer.status_code, answer.text) == (unknown.status_code, unknown.text), ids
        assert world.first.marker.casefold() not in everything_in(answer).casefold()
    assert_first_untouched(world)


@pytest.mark.parametrize("route", NOT_PUBLIC)
def test_a_valid_request_neither_shows_nor_changes_anothers_data(world: World, route: str) -> None:
    """The second developer's own requests succeed; the first one's data reaches neither the
    answer nor what the AI and the searches are asked."""
    second = world.second
    variants = [{}] if API_PREFIX in route else [{}, {"HX-Request": "true"}]
    for headers in variants:
        restore(world.engine, world.before)
        asked = Outside.naming(second.marker, second.custom_skill)
        asked.answer(second.client)

        answer = send(second.client, route, usable_ids(second, route), headers=headers)

        assert answer.status_code < 400, f"not a valid request: {answer.text}"
        shown = everything_in(answer) + asked.was_sent()
        assert world.first.marker.casefold() not in shown.casefold()
        assert_first_untouched(world)


@pytest.mark.parametrize("page", ["/profile", "/roadmaps/{}", "/api/v1/roadmaps/{}/path"])
def test_the_first_developer_does_see_their_own_texts(world: World, page: str) -> None:
    """The marker the tests above look for is really shown."""
    assert world.first.marker in world.first.client.get(page.format(world.first.role_roadmap)).text


@pytest.mark.parametrize("route", NOT_PUBLIC)
def test_without_a_signed_in_developer_the_route_refuses(world: World, route: str) -> None:
    answer = send(world.nobody, route, usable_ids(world.first, route), follow_redirects=False)

    if API_PREFIX in route:
        assert answer.status_code == 401
    else:
        assert (answer.status_code, answer.headers["Location"]) == (303, "/")
    assert world.first.marker.casefold() not in everything_in(answer).casefold()
    assert dump(world.engine) == world.before


# --- Known gap -------------------------------------------------------------------------------


class CustomSkillSeen(AssertionError):
    """The first developer's spelling of a custom skill reached the second."""


@pytest.mark.xfail(
    raises=CustomSkillSeen,
    strict=True,
    reason="#260 part F: custom_skills has no owner, so its names are shared by everyone",
)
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
        ("POST /roadmaps/{roadmap_id}/additions", {"name": "adaonly lang", "level": "Expert"}),
        # The AI or a job post names it
        ("POST /roadmaps/free-text", {"goal_text": "Become a data engineer"}),
        ("POST /roadmaps/{roadmap_id}/market", None),
        ("POST /roadmaps/{roadmap_id}/product-needs", None),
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

    if answer.status_code >= 400:
        pytest.fail(f"not a valid request: {answer.text}")
    if world.first.custom_skill in answer.text:
        raise CustomSkillSeen(route)
