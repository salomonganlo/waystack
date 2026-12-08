"""Shared secret and personal-data patterns.

Used by the Claude Code guard hooks, the session-log redactor, the git hooks
and check_submission.py, so every layer agrees on what counts as a leak.

Personal values (OS username, git user name, home path) are read at runtime
and are never written into this repository.
"""

from __future__ import annotations

import getpass
import os
import re
import subprocess
from functools import cache
from pathlib import Path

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


def _git_user_name() -> str:
    try:
        out = subprocess.run(
            ["git", "config", "user.name"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


@cache
def personal_tokens() -> dict[str, str]:
    """Return {token: replacement} for values that identify the person."""
    tokens: dict[str, str] = {}
    # On GitHub Actions the OS user, home folder and git name are the CI machine's
    # (`runner`), not the developer's: as tokens they would flag ordinary words.
    # Every pattern check (home paths, emails, account IDs, keys) still applies.
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return _extra_tokens(tokens)
    home = str(Path.home())
    if home and home != "/":
        tokens[home] = "~"
        tokens[home.replace("/", "-")] = "-~"  # Claude's encoded project dirs
    user = os.environ.get("USER") or getpass.getuser()
    if user and len(user) >= 3:
        tokens[user] = "<user>"
    for part in re.split(r"\s+", _git_user_name()):
        if len(part) >= 3:
            tokens[part] = "<name>"
    return _extra_tokens(tokens)


def _extra_tokens(tokens: dict[str, str]) -> dict[str, str]:
    """Add the values listed in WAYSTACK_REDACT_EXTRA (comma-separated) to `tokens`."""
    extra = os.environ.get("WAYSTACK_REDACT_EXTRA", "")
    for part in filter(None, (p.strip() for p in extra.split(","))):
        tokens[part] = "<redacted>"
    return tokens


@cache
def _personal_re() -> re.Pattern[str] | None:
    toks = sorted(personal_tokens(), key=len, reverse=True)
    if not toks:
        return None
    return re.compile("|".join(re.escape(t) for t in toks), re.IGNORECASE)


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
    pat = _personal_re()
    if pat is not None:
        lookup = {k.lower(): v for k, v in personal_tokens().items()}
        text = pat.sub(lambda m: lookup.get(m.group(0).lower(), "<redacted>"), text)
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
    if personal:
        pat = _personal_re()
        if pat is not None and pat.search(text):
            found.append("personal identifier (home path, username or name)")
        if TMP_PATH_RE.search(text):
            found.append("machine temp path")
        if HOME_PATH_RE.search(text):
            found.append("home path")
        if LOCAL_HOST_RE.search(text):
            found.append("machine hostname")
    return found
