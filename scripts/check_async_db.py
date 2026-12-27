#!/usr/bin/env python3
"""Keep the sync SQLModel session off the event loop (#48, D15).

Under `app/`, it reports:
  (a) an `async def` that uses a `Session` (a parameter or variable typed `Session` or
      `DbSession`) other than by handing it to `run_in_threadpool` (directly, by keyword,
      or through `functools.partial`);
  (b) an `async def` route handler that awaits nothing;
  (c) an `async def` MCP tool: every tool uses the session, and the SDK runs a plain `def` in a
      thread.

    python3 scripts/check_async_db.py [FILE ...]   # default: every .py file under app/

Standard library only, Python 3.9+. Parsing `app/` needs a Python that knows its syntax
(3.12), so the pre-commit hook runs it with the project's.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
ROUTE_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options", "api_route"}
TOOL_DECORATORS = {"tool"}
SESSION_TYPES = {"Session", "DbSession"}
THREADPOOL_CALLS = {"run_in_threadpool", "run_sync", "to_thread"}
FIX_A = (
    "move the DB work into a sync helper and call it with"
    " `await run_in_threadpool(helper, session, ...)`."
)


class Problem(NamedTuple):
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def _own_nodes(function: ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """The nodes of `function`'s body, without those of nested functions and lambdas."""
    stack: list[ast.AST] = list(function.body)
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(node))


def _is_decorated(function: ast.AsyncFunctionDef, names: set[str]) -> bool:
    """Whether a decorator is a call such as `@router.get(...)`, with a method of `names`."""
    return any(
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr in names
        for decorator in function.decorator_list
    )


def _awaits(function: ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for node in _own_nodes(function)
    )


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_session_type(annotation: ast.AST | None) -> bool:
    """`Session`, `DbSession`, `sqlmodel.Session` or `Annotated[Session, ...]`."""
    return annotation is not None and any(
        _name(node) in SESSION_TYPES for node in ast.walk(annotation)
    )


def _session_names(function: ast.AsyncFunctionDef) -> set[str]:
    """Parameters and variables typed `Session`, and sessions opened with `with Session(...)`."""
    arguments = function.args
    names = {
        argument.arg
        for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
        if _is_session_type(argument.annotation)
    }
    for node in _own_nodes(function):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and _is_session_type(node.annotation)
        ):
            names.add(node.target.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            names.update(
                item.optional_vars.id
                for item in node.items
                if isinstance(item.optional_vars, ast.Name)
                and isinstance(item.context_expr, ast.Call)
                and _name(item.context_expr.func) in SESSION_TYPES
            )
    return names


def _handed_over(call: ast.Call) -> Iterator[ast.expr]:
    """The arguments `call` passes on, positional or keyword, and those of a `partial`."""
    for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
        yield argument
        if isinstance(argument, ast.Call) and _name(argument.func) == "partial":
            yield from _handed_over(argument)


def _session_uses(function: ast.AsyncFunctionDef) -> list[ast.Name]:
    """Each use of a session on the event loop: anything but handing it to the threadpool."""
    names = _session_names(function)
    handed_over = {
        id(argument)
        for node in _own_nodes(function)
        if isinstance(node, ast.Call) and _name(node.func) in THREADPOOL_CALLS
        for argument in _handed_over(node)
    }
    return [
        node
        for node in _own_nodes(function)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in names
        and id(node) not in handed_over
    ]


def check_source(source: str, path: str) -> list[Problem]:
    problems: list[Problem] = []
    for function in ast.walk(ast.parse(source, path)):
        if not isinstance(function, ast.AsyncFunctionDef):
            continue
        uses = _session_uses(function)
        if uses:
            first = min(use.lineno for use in uses)
            message = f"`{function.name}` uses the sync `Session` on the event loop: {FIX_A}"
            problems.append(Problem(path, first, message))
        if _is_decorated(function, ROUTE_DECORATORS) and not _awaits(function):
            problems.append(
                Problem(
                    path,
                    function.lineno,
                    f"async route `{function.name}` awaits nothing: make it a plain `def`"
                    " (FastAPI runs it in its threadpool).",
                )
            )
        if _is_decorated(function, TOOL_DECORATORS):
            problems.append(
                Problem(
                    path,
                    function.lineno,
                    f"async tool `{function.name}`: make it a plain `def` (the MCP SDK runs it in"
                    " a thread).",
                )
            )
    return sorted(problems)


def _shown(path: Path) -> str:
    """`path` relative to the repository when it is inside it."""
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def main(argv: list[str]) -> int:
    paths = [Path(arg) for arg in argv] or sorted((ROOT / "app").rglob("*.py"))
    problems: list[Problem] = []
    for path in paths:
        try:
            problems.extend(check_source(path.read_text(encoding="utf-8"), _shown(path)))
        except SyntaxError as exc:  # e.g. Python 3.12 syntax read by an older Python
            version = ".".join(map(str, sys.version_info[:2]))
            message = f"Python {version} cannot parse it ({exc.msg}): run with the project's Python."
            problems.append(Problem(_shown(path), exc.lineno or 0, message))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
