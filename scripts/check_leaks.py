#!/usr/bin/env python3
"""Find secrets and personal details in the repository's files, whatever their size.

    python3 scripts/check_leaks.py                  every tracked file, plus edited and new ones
    python3 scripts/check_leaks.py --staged         what the next commit adds (pre-commit)
    python3 scripts/check_leaks.py --push REMOTE    every commit a push sends (pre-push; reads
                                                    git's ref lines on stdin)

Prints the file, the kind of leak and its line, never the value. Exits 1 on a leak; a git
error is a traceback, so a check that could not run never passes.

A leak that reaches a public commit can't be removed without rewriting history, which the
rules forbid. That is why the commit and the push are checked, not only the final files.

Nothing is cached: the full check takes a second or two, and a stale "clean" would hide a leak.
Standard library only (Python 3.9), so it runs before the app's environment exists.
"""

from __future__ import annotations

import multiprocessing
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import _leaks  # noqa: E402

ENV_FILE = re.compile(r"(^|/)\.env(\.[A-Za-z0-9_-]+)?$")
ENV_TEMPLATE = re.compile(r"(^|/)\.env\.(example|sample|template)$")
# Random bytes can look like an address or a name, so only secrets are looked for here.
BINARY = (".png", ".jpg", ".gif", ".ico", ".db", ".sqlite")
SESSION_ID = re.compile(r'"(accountUuid|organizationUuid|sessionId)"')

GITLINK = "160000"
BATCH_BYTES = 8_000_000  # read by one worker at a time
PARALLEL_FROM = 20_000_000  # below this, starting processes costs more than it saves


class Item(NamedTuple):
    """Content to check: a git blob, or the file on disk when `sha` is empty."""

    path: str
    sha: str = ""


def git(root: Path, *args: str, stdin: bytes = b"") -> bytes:
    return subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, check=True).stdout


def _is_null(sha: str) -> bool:
    """git's all-zero hash: there is no such object."""
    return not sha.strip("0")


def names(raw: bytes) -> list[str]:
    return [os.fsdecode(name) for name in raw.split(b"\0") if name]


# --- What to check --------------------------------------------------------------------------


def _changed_blobs(raw: bytes) -> list[Item]:
    """The new side of each entry of git's `--raw -z` output. A merge's combined entry has one
    colon, mode and hash more per extra parent; its result always comes last."""
    fields = names(raw)
    blobs = []
    for meta, path in zip(fields[0::2], fields[1::2]):
        parents = len(meta) - len(meta.lstrip(":"))
        parts = meta.lstrip(":").split()
        mode, sha = parts[parents], parts[2 * parents + 1]
        if mode != GITLINK and not _is_null(sha):  # a submodule, or a deleted file
            blobs.append(Item(path, sha))
    return blobs


def staged_blobs(root: Path) -> list[Item]:
    return _changed_blobs(
        git(root, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "-z")
    )


def pushed_blobs(root: Path, remote: str, ref_lines: Iterable[str]) -> list[Item]:
    """Every file version added by a commit the remote does not have yet, intermediate
    commits included. A merge adds only what differs from all its parents: the rest came
    with a commit that is checked itself or is already on the remote."""
    tips, known = [], []
    for line in ref_lines:
        if not line.strip():
            continue
        _, local_sha, _, remote_sha = line.split()
        if _is_null(local_sha):  # deletes a remote branch: sends nothing
            continue
        tips.append(local_sha)
        if not _is_null(remote_sha) and _has_commit(root, remote_sha):
            known.append(f"^{remote_sha}")
    if not tips:
        return []
    if remote in git(root, "remote").decode().split():
        known += ["--not", f"--remotes={remote}"]
    commits = git(root, "rev-list", *tips, *known)
    return _changed_blobs(
        git(
            root,
            *("diff-tree", "--stdin", "--root", "-r", "-c", "--raw", "--no-abbrev"),
            *("--no-renames", "--no-commit-id", "-z"),
            stdin=commits,
        )
    )


def _has_commit(root: Path, sha: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=root, capture_output=True, check=False
    )
    return result.returncode == 0


def tree_items(root: Path) -> list[Item]:
    """Every tracked file as git holds it, plus the files on disk that differ or are new."""
    items = []
    for entry in names(git(root, "ls-files", "--stage", "-z")):
        meta, path = entry.split("\t", 1)
        mode, sha, _ = meta.split()
        if mode != GITLINK:
            items.append(Item(path, sha))
    on_disk = names(git(root, "ls-files", "-m", "-o", "--exclude-standard", "-z"))
    return items + [
        Item(path)
        for path in dict.fromkeys(on_disk)
        if (root / path).is_symlink() or (root / path).is_file()
    ]


# --- Checking it ----------------------------------------------------------------------------


def policy(path: str) -> str:
    """Which checks a path gets: the same content can be fine in code and a leak in a log."""
    if path.startswith("agent-logs/"):
        return "log"
    if path.startswith(".worklog/") or path.endswith(".md"):
        return "text"
    return "binary" if path.endswith(BINARY) else "code"


def scan_content(content: bytes, rules: str) -> list[str]:
    """Describe each leak in a file checked under `rules` (see `policy`)."""
    text = content.decode("utf-8", errors="replace")
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    if rules == "binary":
        secrets = {check.kind for check in _leaks.SECRET_CHECKS.values()}
        return [str(f) for f in _leaks.scan(text, personal=False) if f.kind in secrets]
    found = _leaks.find_leaks(text, personal=rules != "code")
    if rules == "log" and (m := SESSION_ID.search(text)):
        line = text.count("\n", 0, m.start()) + 1
        found.append(f"account/session id field (line {line})")
    return found


def _contents(root: Path, items: list[Item]) -> Iterator[bytes]:
    """The bytes of each item, in order. Raises when git lacks a blob."""
    shas = [item.sha for item in items if item.sha]
    out = git(root, "cat-file", "--batch", stdin="\n".join(shas).encode()) if shas else b""
    at = 0
    for item in items:
        if not item.sha:
            path = root / item.path
            yield os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
            continue
        # Each blob comes as "<sha> blob <size>\n<bytes>\n".
        end = out.index(b"\n", at)
        header = out[at:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise RuntimeError(f"git cannot read the content of blob {item.sha}")
        at = end + 1 + int(header[2])
        yield out[end + 1 : at]
        at += 1


def scan_batch(root: Path, items: list[Item]) -> list[list[str]]:
    return [
        scan_content(content, policy(item.path))
        for item, content in zip(items, _contents(root, items))
    ]


def _start_worker(tokens: dict[str, _leaks.Personal]) -> None:
    """Give a worker the parent's personal values, so all look for exactly the same ones."""
    _leaks.personal_tokens = lambda: tokens


def _sizes(root: Path, items: list[Item]) -> list[int]:
    shas = [item.sha for item in items if item.sha]
    out = git(root, "cat-file", "--batch-check=%(objectsize)", stdin="\n".join(shas).encode())
    sizes = iter(out.split(b"\n"))
    return [int(next(sizes)) if i.sha else (root / i.path).lstat().st_size for i in items]


def _batches(items: list[Item], sizes: list[int]) -> list[list[Item]]:
    """Groups of about BATCH_BYTES, the largest files first so that none is left to the end."""
    batches: list[list[Item]] = []
    room = 0
    for size, item in sorted(zip(sizes, items), reverse=True):
        if size > room or not batches:
            batches.append([])
            room = BATCH_BYTES
        batches[-1].append(item)
        room -= size
    return batches


def _scan_all(root: Path, items: list[Item]) -> dict[Item, list[str]]:
    """The leaks of each item, looked for on every core when there is a lot to read."""
    sizes = _sizes(root, items)
    batches = _batches(items, sizes)
    workers = min(os.cpu_count() or 1, len(batches))
    if workers < 2 or sum(sizes) < PARALLEL_FROM:
        results = [scan_batch(root, batch) for batch in batches]
    else:
        with ProcessPoolExecutor(
            workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_start_worker,
            initargs=(_leaks.personal_tokens(),),
        ) as pool:
            results = list(pool.map(scan_batch, [root] * len(batches), batches))
    return {i: found for batch, res in zip(batches, results) for i, found in zip(batch, res)}


def problems(root: Path, items: Iterable[Item]) -> list[str]:
    """Describe each leak in `items` as `path: kind (line n)`."""
    found: set[str] = set()
    # The same content under the same rules is scanned once, for all its paths.
    same: dict[str, list[Item]] = {}
    for item in items:
        if ENV_FILE.search(item.path) and not ENV_TEMPLATE.search(item.path):
            found.add(f"{item.path}: env files are never committed")  # and never read here
        else:
            key = f"{item.sha}:{policy(item.path)}" if item.sha else item.path
            same.setdefault(key, []).append(item)
    scanned = _scan_all(root, [copies[0] for copies in same.values()])
    for copies in same.values():
        found |= {f"{item.path}: {leak}" for item in copies for leak in scanned[copies[0]]}
    return sorted(_leaks.redact_text(problem) for problem in found)  # a path can name someone


def main(argv: list[str], root: Path = ROOT) -> int:
    if not argv:
        items = tree_items(root)
    elif argv == ["--staged"]:
        items = staged_blobs(root)
    elif len(argv) == 2 and argv[0] == "--push":
        items = pushed_blobs(root, argv[1], sys.stdin)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    if not (found := problems(root, items)):
        return 0
    for problem in found:
        print(f"LEAK {problem}", file=sys.stderr)
    print(
        "Fix the file (logs: `python3 .claude/hooks/export_session_log.py --all --force`, or for "
        "a log exported before a new pattern `python3 scripts/redact_logs.py --in-place FILE`), "
        "then stage it again.",
        file=sys.stderr,
    )
    if argv and argv[0] == "--push":
        print(
            "A leak in an earlier commit is still sent after a later fix: replace a leaked key "
            "first, then ask the owner how to publish the branch without that commit.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
