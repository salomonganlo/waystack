"""The async-DB check: no sync SQLModel session on the event loop (#48).

It runs from the pre-commit hook on staged `app/` files, and here over the whole of `app/`.
"""

import importlib.util
from pathlib import Path
from textwrap import dedent
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_async_db.py"


def load_check_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_async_db", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load_check_script()


def problems(source: str) -> list[str]:
    return [str(problem) for problem in check.check_source(dedent(source), "app/api/x.py")]


def test_an_async_route_with_no_await_is_reported_with_its_line_and_the_fix() -> None:
    source = """
        @router.get("/")
        async def show(session: DbSession) -> str:
            return "page"
    """

    assert problems(source) == [
        "app/api/x.py:3: async route `show` awaits nothing: make it a plain `def`"
        " (FastAPI runs it in its threadpool)."
    ]


def test_an_async_route_that_awaits_is_not_reported_for_that() -> None:
    source = """
        @router.post("/scan")
        async def scan(github: GitHub) -> str:
            return await github.scan("octocat")
    """

    assert problems(source) == []


def test_a_plain_def_route_and_an_undecorated_async_function_are_left_alone() -> None:
    source = """
        @router.get("/")
        def show(session: DbSession) -> str:
            return session.exec(select(Developer)).first()

        async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
            yield
    """

    assert problems(source) == []


def test_an_async_mcp_tool_is_reported_even_if_it_awaits() -> None:
    source = """
        @server.tool(title="Read the gap")
        async def get_gap() -> str:
            return await gap()

        @server.tool()
        def get_path() -> str:
            return "path"
    """

    assert problems(source) == [
        "app/api/x.py:3: async tool `get_gap`: make it a plain `def` (the MCP SDK runs it in"
        " a thread)."
    ]


FIX_A = (
    "move the DB work into a sync helper and call it with"
    " `await run_in_threadpool(helper, session, ...)`."
)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            """
            @router.post("/evidence")
            async def submit(session: DbSession, reviewer: Reviewer) -> str:
                review = await reviewer.review()
                session.add(review)
                return "done"
            """,
            id="a method of a DbSession parameter",
        ),
        pytest.param(
            """
            async def store(session: Session, review: Review) -> None:
                await asyncio.sleep(0)
                session.add(review)
            """,
            id="a method of a Session parameter of a helper",
        ),
        pytest.param(
            """
            async def store(session: Annotated[Session, Depends(get_session)]) -> None:
                await asyncio.sleep(0)
                session.add(review)
            """,
            id="a method of an Annotated[Session, ...] parameter",
        ),
        pytest.param(
            """
            @router.post("/goal")
            async def plan(session: DbSession, planner: Planner) -> str:
                plan = await planner.plan()
                return render_goal_panel(request, session, plan)
            """,
            id="a DbSession passed to a sync helper",
        ),
        pytest.param(
            """
            async def store(engine: Engine) -> None:
                await asyncio.sleep(0)
                with Session(engine) as session:
                    session.add(review)
            """,
            id="a Session opened in the function",
        ),
        pytest.param(
            """
            async def store(engine: Engine) -> None:
                await asyncio.sleep(0)
                session: Session = make_session(engine)
                session.commit()
            """,
            id="a variable annotated Session",
        ),
    ],
)
def test_an_async_function_using_a_session_is_reported_with_the_fix(source: str) -> None:
    found = problems(source)

    assert len(found) == 1
    assert found[0].startswith("app/api/x.py:")
    assert "uses the sync `Session`" in found[0]
    assert found[0].endswith(FIX_A)


def test_handing_the_session_to_run_in_threadpool_is_allowed() -> None:
    source = """
        @router.post("/evidence")
        async def submit(session: DbSession, reviewer: Reviewer, step_id: int) -> str:
            checkpoint = await run_in_threadpool(prepare_review, session, step_id)
            review = await reviewer.review(checkpoint)
            await run_in_threadpool(partial(log_review, session, review))
            return await run_in_threadpool(store_review, review=review, session=session)

        def store_review(session: Session, review: Review) -> str:
            session.add(review)
            session.commit()
            return "done"
    """

    assert problems(source) == []


def test_a_sync_function_nested_in_an_async_one_may_use_the_session() -> None:
    source = """
        async def submit(session: Session) -> None:
            def store() -> None:
                session.commit()

            await run_in_threadpool(store)
    """

    assert problems(source) == []


def test_the_whole_app_keeps_the_session_off_the_event_loop() -> None:
    found = [
        str(problem)
        for path in sorted((ROOT / "app").rglob("*.py"))
        for problem in check.check_source(path.read_text(encoding="utf-8"), str(path))
    ]

    assert found == []
