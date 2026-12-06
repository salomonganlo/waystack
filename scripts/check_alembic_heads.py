#!/usr/bin/env python3
"""Fail when the Alembic migrations have more than one head.

Two feature branches that each add a migration on the same parent merge with no
git conflict (the files have different names), but leave two heads, and the
app's `upgrade head` at startup then fails.

    python3 scripts/check_alembic_heads.py              # the working tree
    python3 scripts/check_alembic_heads.py --staged     # the index (pre-commit)
    python3 scripts/check_alembic_heads.py --rev <sha>  # a commit (pre-push)

Standard library only: it reads `revision` and `down_revision` with `ast`
instead of importing Alembic, so it runs before the app's environment exists.
It also runs on Python 3.9 (a GUI git client may run hooks with the system
`python3`), so no `match` statements.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = "migrations/versions"


class UnreadableMigration(ValueError):
    """A migration whose revision ids are not plain literals."""


def assignment(node: ast.stmt) -> tuple[str, ast.expr] | None:
    """`name = value` or `name: type = value` at module level, else None."""
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
        return node.target.id, node.value
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    ):
        return node.targets[0].id, node.value
    return None


def revision_ids(source: str) -> tuple[str | None, set[str]]:
    """The file's revision id and the ids it revises (several for a merge revision)."""
    values: dict[str, object] = {}
    try:
        body = ast.parse(source).body
    except SyntaxError as error:
        raise UnreadableMigration(f"cannot parse it (line {error.lineno})") from None
    for node in body:
        found = assignment(node)
        if found and found[0] in {"revision", "down_revision"}:
            name, value = found
            try:
                values[name] = ast.literal_eval(value)
            except ValueError:
                raise UnreadableMigration(f"cannot read {name}") from None
    revision, down = values.get("revision"), values.get("down_revision")
    if isinstance(down, str):
        parents = {down}
    elif isinstance(down, (tuple, list)):
        parents = {str(p) for p in down}
    else:
        parents = set()
    return (revision if isinstance(revision, str) else None), parents


def heads(sources: dict[str, str]) -> list[str]:
    """Revisions that no other revision builds on, sorted."""
    revisions: set[str] = set()
    parents: set[str] = set()
    for name, source in sources.items():
        try:
            revision, revises = revision_ids(source)
        except UnreadableMigration as error:
            raise UnreadableMigration(f"{name}: {error}") from None
        if revision:
            revisions.add(revision)
            parents |= revises
    return sorted(revisions - parents)


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def read_sources(root: Path, *, staged: bool, rev: str | None) -> dict[str, str]:
    if not staged and rev is None:
        return {p.name: p.read_text(encoding="utf-8") for p in (root / VERSIONS).glob("*.py")}
    if staged:
        names = git(root, "ls-files", "--cached", "--", f"{VERSIONS}/*.py").split()
        prefix = ":"
    else:
        names = git(root, "ls-tree", "-r", "--name-only", rev or "HEAD", "--", VERSIONS).split()
        prefix = f"{rev}:"
    return {n: git(root, "show", f"{prefix}{n}") for n in names if n.endswith(".py")}


def main(argv: list[str], root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--staged", action="store_true", help="check the index")
    where.add_argument("--rev", help="check this commit")
    args = parser.parse_args(argv)
    try:
        found = heads(read_sources(root, staged=args.staged, rev=args.rev))
    except UnreadableMigration as error:
        print(
            f"Alembic check: {error}. Fix the migration; revision and down_revision "
            "must be a plain string, tuple or None.",
            file=sys.stderr,
        )
        return 1
    if len(found) <= 1:
        return 0
    print(
        f"Alembic has {len(found)} heads: {', '.join(found)}. A branch added a migration on an "
        "old parent: set its down_revision to develop's head (uv run alembic heads), "
        "then check that one head is left.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
