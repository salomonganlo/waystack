"""Shared secret and personal-data patterns.

Used by the Claude Code guard hooks, the session-log redactor and check_leaks.py
(git hooks and CI), so every layer agrees on what counts as a leak.

Session logs hold hundreds of megabytes, so the slow patterns never read a whole text:
`_Check.near` finds, with plain string searches, every place where the pattern could
match, and the pattern itself then decides on the lines around those places only. That
is exact because no pattern can match across a line break, and `near` only ever offers
too much (tests/unit/test_leak_scan.py compares both ways).

Personal values (OS username, git user name, home path) are read at runtime
and are never written into this repository.
"""

from __future__ import annotations

import getpass
import os
import pwd
import re
import subprocess
from collections.abc import Callable, Iterable, Iterator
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
    "github-fine-grained-token": re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
    "google-oauth-secret": re.compile(r"GOCSPX-[A-Za-z0-9_\-]{20,}"),
    "tavily-key": re.compile(r"tvly-[A-Za-z0-9_\-]{20,}"),
    "aws-access-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private-key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    # A quoted value after a secret's name and `:` or `=`: `"client_secret": "…"`, also with the
    # quotes escaped, and `NAME_KEY='…'`. In lower case only some keys are secrets: `sort_key` and
    # `cache-key` are not. In upper case every `_KEY` is, but for a database's or a cache's. The value needs a digit or both cases, as a random one has:
    # `your-client-secret-here` passes. `keep` stays when the redactor replaces the value.
    "quoted-secret": re.compile(
        r"(?P<keep>(?:[Ss]ecret|SECRET|[Tt]oken|TOKEN|[Pp]assword|PASSWORD|API-?KEY"
        r"|(?<!PRIMARY)(?<!FOREIGN)(?<!SORT)(?<!PARTITION)(?<!CACHE)[_-]KEY"
        r"|(?:[Aa]pi|API|[Ss]ecret|[Pp]rivate|[Aa]ccess|[Ss]igning|[Cc]lient|[Ee]ncryption|[Aa]uth)"
        r"[_-]?[Kk]ey)"
        r"\\*[\"'`]?[ \t]*[:=][ \t]*\\*[\"'`])"
        r"(?:(?=[^\s\"'`\\]*[0-9])|(?=[^\s\"'`\\]*[a-z])(?=[^\s\"'`\\]*[A-Z]))"
        r"[A-Za-z0-9_\-+/=]{16}[^\s\"'`\\]*"
    ),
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
# calls out; Python's threading.local is the one known name of this shape. The letter of a
# JSON-escaped line break or tab before a `.local` folder (`\\n.local/`) is no host.
LOCAL_HOST_RE = re.compile(
    r"(?<![\w.-])(?!threading\.local\b)(?!(?<=\\)[nrt]\.local)[A-Za-z0-9][A-Za-z0-9-]*\.local(?!\.?[\w-]|\()"
)


# A noreply author email holds the GitHub account ID and login: `<id>+<login>@…`.
NOREPLY_EMAIL_RE = re.compile(
    r"(\d+)\+([A-Za-z0-9._-]+)@users\.noreply\.github\.com", re.IGNORECASE
)

# An account or organization ID next to its label: `"accountUuid": "…"`, `organization_id=…`,
# `"account": {"uuid": "…"}`, `"organizations": ["…"]` or `/organizations/<uuid>`. Any number of backslashes may stand
# before a quote, as a log holds JSON inside JSON; the runs have a limit, so that a long one
# after a label takes no quadratic time. The value is a UUID, with or without dashes, or its
# first 8 characters or more. Eight digits alone count only as a quoted `uuid`: as an `id` they
# are more likely another number. `keep` is what the redactor leaves in place, so that the JSON
# around the ID stays valid.
_LABEL_END = r"[\\\"'`* \t]{0,80}[:=][\\\"'`* \t]{0,80}"
# From `account` to a field of its object, past other fields and escaped line breaks.
_INTO_OBJECT = r"s?[\\\"'` \t]{0,80}[:=][\\n\[ \t]{0,80}\{[^{}\n]{0,200}?(?<![\w-])"
ACCOUNT_ID_RE = re.compile(
    r"(?P<keep>(?:[Aa]ccount|ACCOUNT|[Oo]rgani[sz]ation|ORGANI[SZ]ATION|(?<![A-Za-z])(?:[Oo]rg|ORG))"
    rf"(?:(?:[ _-]?|{_INTO_OBJECT})(?:(?P<uuid>[Uu]uid|UUID)|[Ii]d|ID){_LABEL_END}"
    r"|s[\\/]{1,40}(?=[0-9A-Fa-f]{8}-)"
    # `"organizations": ["…", "…"]`, also past the ones already redacted.
    r"|(?:[ _-]?(?:[Uu]uid|UUID|[Ii]d|ID))?s[\\\"'` \t]{0,80}[:=][\\n \t]{0,80}"
    r"\[(?:<id>|[\\n\"'`, \t]){0,200}(?=[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-)))"
    r"(?:(?=[0-9]{0,7}[A-Fa-f]|[0-9]{8}-)[0-9A-Fa-f]{8}[0-9A-Fa-f-]{0,28}"
    r"|(?(uuid)(?<=[\"'`])[0-9]{8}|(?!)))(?![0-9A-Za-z-])"
)
# Claude Code names the folder of synced skills `<account>_<organization>`. A pair of UUIDs
# is that name on its own (`ls`), or in the encoded name of a project folder.
_UUID = r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
SYNCED_FOLDER_RE = re.compile(
    rf"{_UUID}[_-]{_UUID}|(?P<keep>synced[\\/]+)"
    # A part of one; eight digits need more behind them, as a date does not have.
    r"(?=[0-9]{0,7}[A-Fa-f]|[0-9]{8}-[0-9A-Fa-f]{4})[0-9A-Fa-f]{8}(?![0-9A-Za-z])[0-9A-Fa-f_-]*"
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


def _email_allowed(email: str) -> bool:
    return email.lower().endswith(ALLOWED_EMAIL_SUFFIXES)


# --- Where a pattern could match: cheap searches that may offer too much, never too little ---


def _offsets(text: str, *literals: str) -> Iterator[int]:
    for literal in literals:
        at = text.find(literal)
        while at != -1:
            yield at
            at = text.find(literal, at + 1)


def _near(*literals: str) -> Callable[[str], Iterator[int]]:
    """Places that hold a literal every match of the pattern contains."""
    return lambda text: _offsets(text, *literals)


ASSIGNMENT_RE = re.compile(r"(?i)=[ \t]*['\"]?[A-Za-z0-9_\-]{16}")
SECRET_NAME_RE = re.compile(r"(?i)API_KEY|SECRET|TOKEN|PASSWORD")


def _near_assigned_secret(text: str) -> Iterator[int]:
    """`=` signs followed by a long value, with a secret's name just before them."""
    for m in ASSIGNMENT_RE.finditer(text):
        end = m.start()
        while end and text[end - 1] in " \t":
            end -= 1
        if SECRET_NAME_RE.search(text, max(0, end - len("PASSWORD")), end):
            yield m.start()


SECRET_WORDS = ("ecret", "ECRET", "oken", "OKEN", "assword", "ASSWORD", "key", "Key", "KEY")
QUOTED_VALUE_RE = re.compile(
    rf"(?:{'|'.join(SECRET_WORDS)})\\*[\"'`]?[ \t]*[:=][ \t]*\\*[\"'`][A-Za-z0-9_\-+/=]{{16}}"
)


def _near_quoted_secret(text: str) -> Iterator[int]:
    """Ends of a secret's name (or of another name) with a long quoted value behind them."""
    for at in _offsets(text, *SECRET_WORDS):
        if QUOTED_VALUE_RE.match(text, at):
            yield at


ACCOUNT_WORDS = ("ccount", "CCOUNT", "rgani", "RGANI", "org", "Org", "ORG")


def _near_account_id(text: str) -> Iterator[int]:
    """Labels with an ID behind them. A word is found from its first or its second letter."""
    for at in _offsets(text, *ACCOUNT_WORDS):
        if ACCOUNT_ID_RE.match(text, at) or (at and ACCOUNT_ID_RE.match(text, at - 1)):
            yield at


UUID_PAIR_RE = re.compile(r"-[0-9A-Fa-f]{12}[_-][0-9A-Fa-f]{8}-")


def _near_synced_folder(text: str) -> Iterator[int]:
    yield from _offsets(text, "synced/", "synced\\")
    for m in UUID_PAIR_RE.finditer(text):
        yield m.start()


EMAIL_DOMAIN_RE = re.compile(r"@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
EMAIL_LOCAL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._%+-"
)


def _near_email(text: str) -> Iterator[int]:
    """`@domain` parts of addresses that are not allowed. The `n` of a JSON-escaped line
    break before a decorator (`\\n@pytest.fixture`) is no local part, as in EMAIL_RE."""
    for m in EMAIL_DOMAIN_RE.finditer(text):
        at = m.start()
        if (
            at
            and text[at - 1] in EMAIL_LOCAL_CHARS
            and not (at > 1 and text[at - 2] == "\\")
            and not _email_allowed(m.group(0))
        ):
            yield at


# The only other characters that case-insensitive matching pairs with an ASCII letter.
ASCII_LOOKALIKES = {
    "\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}": "i",
    "\N{LATIN SMALL LETTER DOTLESS I}": "i",
    "\N{LATIN SMALL LETTER LONG S}": "s",
    "\N{KELVIN SIGN}": "k",
}


@cache
def _needles(tokens: tuple[str, ...]) -> tuple[str, ...] | None:
    """Lower-case ASCII parts, one of which is in any match of a personal token; None when
    a token has no such part (or spans lines), so that only the pattern can tell."""
    parts: set[str] = set()
    for token in tokens:
        part = max(re.findall(r"[\x00-\x7f]+", token), key=len, default="")
        if not part or "\n" in token:
            return None
        parts.add(part.lower())
    # A home path holds the user name: looking for the shorter one finds both.
    return tuple(p for p in parts if not any(q != p and q in p for q in parts))


def _personal_spans(text: str) -> Iterable[tuple[int, int]]:
    needles = _needles(tuple(personal_tokens()))
    if needles is None:
        return [(0, len(text))]
    if not needles:
        return []
    folded = text
    for char, letter in ASCII_LOOKALIKES.items():
        folded = folded.replace(char, letter)
    # Every other character keeps its length in lower case, so offsets stay the same.
    return _lines_at(text, _offsets(folded.lower(), *needles))


def _lines_at(text: str, offsets: Iterable[int]) -> Iterator[tuple[int, int]]:
    """(start, end) of each line that holds an offset, once, in order."""
    end = -1
    for at in sorted(offsets):
        if at <= end:
            continue
        start = text.rfind("\n", 0, at) + 1
        end = text.find("\n", at)
        end = len(text) if end == -1 else end
        yield start, end


def _personal_hits(text: str) -> Iterator[tuple[int, Personal]]:
    if (pat := _personal_re()) is None:
        return
    for start, end in _personal_spans(text):
        for m in pat.finditer(text[start:end]):
            yield start + m.start(), _personal_of(m)


class _Check(NamedTuple):
    kind: str
    pattern: re.Pattern[str]
    # Offsets where the pattern could match. None: it starts with a literal, so `re`
    # itself is fast over the whole text.
    near: Callable[[str], Iterator[int]] | None = None

    def first(self, text: str) -> int | None:
        """The offset of the first match."""
        spans = [(0, len(text))] if self.near is None else _lines_at(text, self.near(text))
        for start, end in spans:
            for m in self.pattern.finditer(text[start:end]):
                if self.pattern is not EMAIL_RE or not _email_allowed(m.group(0)):
                    return start + m.start()
        return None

    def sub(self, replacement: str, text: str) -> str:
        if self.near is not None and next(self.near(text), None) is None:
            return text
        if self.pattern is EMAIL_RE:
            return self.pattern.sub(
                lambda m: m.group(0) if _email_allowed(m.group(0)) else replacement, text
            )
        return self.pattern.sub(replacement, text)


SECRETS_NEAR = {"assigned-secret": _near_assigned_secret, "quoted-secret": _near_quoted_secret}
SECRET_CHECKS = {
    name: _Check(f"secret ({name})", pat, SECRETS_NEAR.get(name))
    for name, pat in SECRET_PATTERNS.items()
}
EMAIL_CHECK = _Check("email address", EMAIL_RE, _near_email)
NOREPLY_CHECK = _Check("GitHub account ID", NOREPLY_ID_RE, _near("@users.noreply.github.com"))
ACCOUNT_CHECK = _Check("account or organization ID", ACCOUNT_ID_RE, _near_account_id)
SYNCED_CHECK = _Check(
    "synced skills folder (account IDs)", SYNCED_FOLDER_RE, _near_synced_folder
)
TMP_CHECK = _Check("machine temp path", TMP_PATH_RE, _near("/tmp/", "/var/folders/"))
HOME_CHECK = _Check("home path", HOME_PATH_RE, _near("/Users", "/home"))
HOST_CHECK = _Check("machine hostname", LOCAL_HOST_RE, _near(".local"))


def _secret_replacement(name: str) -> str:
    keep = r"\g<keep>" if "keep" in SECRET_PATTERNS[name].groupindex else ""
    return f"{keep}<secret:{name}>"


def redact_labelled(text: str) -> str:
    """Replace the values that only their label gives away, and nothing else. In a line of
    JSON the label can be a key and the value a string of its own, so the redactor runs this
    on the whole line too; what it leaves stays valid JSON."""
    text = SECRET_CHECKS["quoted-secret"].sub(_secret_replacement("quoted-secret"), text)
    # An object with both a `uuid` and an `id` gives them up one at a time.
    while (redacted := ACCOUNT_CHECK.sub(r"\g<keep><id>", text)) != text:
        text = redacted
    return text


def redact_text(text: str) -> str:
    """Replace secrets, emails, temp and home paths, hostnames and personal tokens."""
    for name, check in SECRET_CHECKS.items():
        text = check.sub(_secret_replacement(name), text)
    text = redact_labelled(text)
    text = SYNCED_CHECK.sub(r"\g<keep><id>", text)
    text = NOREPLY_CHECK.sub("<id>", text)
    text = EMAIL_CHECK.sub("<email>", text)
    text = TMP_CHECK.sub("<tmp>", text)
    text = HOME_CHECK.sub("~", text)
    text = HOST_CHECK.sub("<host>", text)
    if (pat := _personal_re()) is not None and next(iter(_personal_spans(text)), None):
        text = pat.sub(lambda m: _personal_of(m).replacement, text)
    return text


class Finding(NamedTuple):
    """A kind of leak and the line of its first match; never the value."""

    kind: str
    line: int

    def __str__(self) -> str:
        return f"{self.kind} (line {self.line})"


def scan(text: str, *, personal: bool = True) -> list[Finding]:
    """Return each kind of leak in `text`. `personal=False` leaves out temp and home paths
    and hostnames, which code may name: they count where a person's details could land
    (logs, worklog, Markdown). Secrets, addresses and the author's identity always count."""
    found: dict[str, int] = {}

    def run(checks: Iterable[_Check]) -> None:
        for check in checks:
            if (at := check.first(text)) is not None:
                found[check.kind] = at

    run([*SECRET_CHECKS.values(), EMAIL_CHECK, NOREPLY_CHECK, ACCOUNT_CHECK, SYNCED_CHECK])
    for at, token in _personal_hits(text):
        found.setdefault(token.label, at)
    if personal:
        run([TMP_CHECK, HOME_CHECK, HOST_CHECK])
    return [Finding(kind, text.count("\n", 0, at) + 1) for kind, at in found.items()]


def find_leaks(text: str, *, personal: bool = True) -> list[str]:
    """Return a short description of each leak found (no secret values)."""
    return [str(finding) for finding in scan(text, personal=personal)]
