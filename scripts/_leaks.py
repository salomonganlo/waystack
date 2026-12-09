"""Shared secret and personal-data patterns.

Used by the Claude Code guard hooks, the session-log redactor, the git hooks
and check_submission.py, so every layer agrees on what counts as a leak.

Personal values (OS username, git user name, home path) are read at runtime
and are never written into this repository.
"""

from __future__ import annotations

import getpass
import os
import pwd
import re
import subprocess
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import NamedTuple

# Real-length secret shapes. Short placeholders such as "sk-..." in docs pass.
SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "anthropic-key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "openai-key": re.compile(r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}"),
    "openrouter-key": re.compile(r"sk-or-v1-[A-Za-z0-9]{20,}"),
    "google-key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "langsmith-key": re.compile(r"lsv2_(?:pt|sk)_[A-Za-z0-9_]{20,}"),
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    "aws-access-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private-key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "assigned-secret": re.compile(
        r"(?i)\b[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)[ \t]*=[ \t]*['\"]?[A-Za-z0-9_\-]{16,}"
    ),
}

EMAIL_RE = re.compile(r"(?<!\\)[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
ALLOWED_EMAIL_SUFFIXES = (
    "@anthropic.com",
    "@example.com",
    "@example.org",
    "@users.noreply.github.com",
)
# A GitHub noreply address starts with the numeric account ID: `<id>+<login>@…`.
# The docs' placeholder ID 12345678 is kept.
NOREPLY_ID_RE = re.compile(
    r"(?<![\w.+-])(?!12345678\+)\d+(?=\+[<>A-Za-z0-9._-]+@users\.noreply\.github\.com)"
)
TMP_PATH_RE = re.compile(r"(?:/private)?/(?:tmp|var/folders)/[^\s\"'`)\]}>,;]*")
# Anyone's home folder, also with JSON-escaped slashes: the user name is the second part.
HOME_PATH_RE = re.compile(r"\\*/(?:Users|home)\\*/[A-Za-z0-9._-]+")
# A machine's mDNS hostname (e.g. a Mac's "<name>-MacBook-Pro.local"), also at the end
# of a sentence. The lookarounds keep file names (settings.local.json, .env.local) and
# calls out; Python's threading.local is the one known name of this shape.
LOCAL_HOST_RE = re.compile(
    r"(?<![\w.-])(?!threading\.local\b)[A-Za-z0-9][A-Za-z0-9-]*\.local(?!\.?[\w-]|\()"
)


# A noreply author email holds the GitHub account ID and login: `<id>+<login>@…`.
NOREPLY_EMAIL_RE = re.compile(
    r"(\d+)\+([A-Za-z0-9._-]+)@users\.noreply\.github\.com", re.IGNORECASE
)
PERSONAL = "personal identifier (home path, username or name)"


class Personal(NamedTuple):
    """How to redact one personal value, and how to name it in a report without showing it."""

    replacement: str
    label: str


def _git_identity() -> tuple[str, str]:
    """Return the local git author (`user.name`, `user.email`); empty when unset."""

    def config(key: str) -> str:
        try:
            out = subprocess.run(
                ["git", "config", key],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return out.stdout.strip()

    return config("user.name"), config("user.email")


# The account GitHub-hosted runners run jobs as.
GITHUB_RUNNER_ACCOUNT = "runner"


def _os_account() -> str:
    """The name of the account this process runs as, from the user database: unlike
    USER, LOGNAME or HOME, no environment variable changes it."""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""


def _on_github_runner() -> bool:
    """Whether this runs on a GitHub-hosted runner. GITHUB_ACTIONS alone is one variable a
    local run could set to silence the personal checks, so the account must also be the
    runner's (#249)."""
    return (
        os.environ.get("GITHUB_ACTIONS") == "true" and _os_account() == GITHUB_RUNNER_ACCOUNT
    )


@cache
def personal_tokens() -> dict[str, Personal]:
    """Return {value: Personal} for the values that identify the person."""
    tokens: dict[str, Personal] = {}
    # On a GitHub-hosted runner the OS user, home folder and git identity are the CI
    # machine's (`runner`), not the developer's: as tokens they would flag ordinary words.
    # Every pattern check (home paths, emails, account IDs, keys) still applies.
    if _on_github_runner():
        return _extra_tokens(tokens)
    home = str(Path.home())
    if home and home != "/":
        tokens[home] = Personal("~", PERSONAL)
        tokens[home.replace("/", "-")] = Personal("-~", PERSONAL)  # Claude's encoded project dirs
    user = os.environ.get("USER") or getpass.getuser()
    if user and len(user) >= 3:
        tokens[user] = Personal("<user>", PERSONAL)
    _author_tokens(tokens)
    return _extra_tokens(tokens)


def _author_tokens(tokens: dict[str, Personal]) -> None:
    """Add the git author's email, noreply account ID and login, and name to `tokens`."""
    name, email = _git_identity()
    if "@" in email:
        tokens.setdefault(email, Personal("<email>", "the author's email"))
    if noreply := NOREPLY_EMAIL_RE.fullmatch(email):
        account_id, login = noreply.groups()
        if len(account_id) >= 5:  # a shorter number would match ordinary counts
            tokens.setdefault(account_id, Personal("<id>", "the author's GitHub account ID"))
        if len(login) >= 3:
            tokens.setdefault(login, Personal("<user>", "the author's GitHub login"))
    for part in (name, *name.split()):
        if len(part) >= 3:
            tokens.setdefault(part, Personal("<name>", "the author's name"))


def _extra_tokens(tokens: dict[str, Personal]) -> dict[str, Personal]:
    """Add the values listed in WAYSTACK_REDACT_EXTRA (comma-separated) to `tokens`."""
    extra = os.environ.get("WAYSTACK_REDACT_EXTRA", "")
    for part in filter(None, (p.strip() for p in extra.split(","))):
        tokens[part] = Personal("<redacted>", PERSONAL)
    return tokens


def _token_re(token: str) -> str:
    # A number only counts on its own, not inside a longer number, hash or ID.
    if token.isdigit():
        return rf"(?<![0-9A-Za-z]){token}(?![0-9A-Za-z])"
    return re.escape(token)


@cache
def _personal_re() -> re.Pattern[str] | None:
    toks = sorted(personal_tokens(), key=len, reverse=True)
    if not toks:
        return None
    return re.compile("|".join(_token_re(t) for t in toks), re.IGNORECASE)


# Case-insensitive matching also pairs a few letters with other characters (`s` with the
# long s, `i` with the dotless and dotted i), whose lower case is no token's: such a match
# still counts, as a plain personal value.
FOLDED_MATCH = Personal("<redacted>", PERSONAL)


def _personal_of(match: re.Match[str]) -> Personal:
    lookup = {k.lower(): v for k, v in personal_tokens().items()}
    return lookup.get(match.group(0).lower(), FOLDED_MATCH)


def _personal_hits(text: str) -> Iterator[tuple[re.Match[str], Personal]]:
    if (pat := _personal_re()) is None:
        return
    for m in pat.finditer(text):
        yield m, _personal_of(m)


def _email_allowed(email: str) -> bool:
    return email.lower().endswith(ALLOWED_EMAIL_SUFFIXES)


def redact_text(text: str) -> str:
    """Replace secrets, emails, temp and home paths, hostnames and personal tokens."""
    for name, pat in SECRET_PATTERNS.items():
        text = pat.sub(f"<secret:{name}>", text)
    text = NOREPLY_ID_RE.sub("<id>", text)
    text = EMAIL_RE.sub(lambda m: m.group(0) if _email_allowed(m.group(0)) else "<email>", text)
    text = TMP_PATH_RE.sub("<tmp>", text)
    text = HOME_PATH_RE.sub("~", text)
    text = LOCAL_HOST_RE.sub("<host>", text)
    if (pat := _personal_re()) is not None:
        text = pat.sub(lambda m: _personal_of(m).replacement, text)
    return text


def find_leaks(text: str, *, personal: bool = True) -> list[str]:
    """Return a short description of each leak found (no secret values)."""
    found: list[str] = []
    for name, pat in SECRET_PATTERNS.items():
        if pat.search(text):
            found.append(f"secret ({name})")
    for m in EMAIL_RE.finditer(text):
        if not _email_allowed(m.group(0)):
            found.append("email address")
            break
    if NOREPLY_ID_RE.search(text):
        found.append("GitHub account ID")
    # The author's git identity is a leak in any file; the rest of the personal checks
    # only where a person's details could land (logs, worklog, Markdown).
    first_line: dict[str, int] = {}
    for m, token in _personal_hits(text):
        if personal or token.label != PERSONAL:
            first_line.setdefault(token.label, text.count("\n", 0, m.start()) + 1)
    found += [f"{label} (line {line})" for label, line in first_line.items()]
    if personal:
        if TMP_PATH_RE.search(text):
            found.append("machine temp path")
        if HOME_PATH_RE.search(text):
            found.append("home path")
        if LOCAL_HOST_RE.search(text):
            found.append("machine hostname")
    return found
