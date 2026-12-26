"""The leak scan's fast search finds exactly what its patterns find (#255).

`_leaks` looks for a cheap literal first and runs each pattern only on the lines that hold it.
Here every pattern also runs over the whole text, the slow way, and both must agree.
Every value is invented and built at runtime, so this file never holds a leak-shaped literal.
"""

import json
import random
import re
import sys
from collections.abc import Iterator

import pytest

from tests.scratch_repo import load_script

leaks = load_script("_leaks")

USER = "quillfeather"
ACCOUNT_ID = "98765432"
AT = "@"
TOKENS = {
    "/" + f"home/{USER}": leaks.Personal("~", leaks.PERSONAL),
    USER: leaks.Personal("<user>", leaks.PERSONAL),
    "Zoë Quill": leaks.Personal("<name>", "the author's name"),
    "Kirsis": leaks.Personal("<name>", "the author's name"),
    ACCOUNT_ID: leaks.Personal("<id>", "the author's GitHub account ID"),
}

LEAKS = {
    "secret (anthropic-key)": "sk-" + "ant-" + "fake" * 6,
    "secret (openai-key)": "sk-" + "fake" * 6,
    "secret (openrouter-key)": "sk-" + "or-v1-" + "fake" * 6,
    "secret (google-key)": "AI" + "za" + "fake5" * 7,
    "secret (langsmith-key)": "lsv2" + "_pt_" + "fake" * 6,
    "secret (github-token)": "gh" + "p_" + "fake" * 8,
    "secret (aws-access-key)": "AK" + "IA" + "FAKE" * 4,
    "secret (private-key)": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "secret (github-fine-grained-token)": "github" + "_pat_" + "fake" * 8,
    "secret (google-oauth-secret)": "GOC" + "SPX-" + "fake" * 6,
    "secret (tavily-key)": "tv" + "ly-" + "fake" * 6,
    "secret (quoted-secret)": "client_" + "secret: '" + "fake5" * 4,
    "secret (assigned-secret)": "my_api_" + "key \t= '" + "fake-" * 4,
    "email address": "someone" + AT + "mail.example.net",
    "GitHub account ID": "87654321+jdoe" + AT + "users.noreply.github.com",
    "account or organization ID": 'account_id\\": "' + "ab12cd34",
    "synced skills folder (account IDs)": "skills/synced/" + "-".join(["ab12cd34", *["0a1b"] * 3]),
    "machine temp path": "/" + "private/tmp/build",
    "home path": "/" + "Users/jdoe-dev",
    "machine hostname": "Demo-MacBook-Pro" + ".local",
    leaks.PERSONAL: USER.upper(),
    "the author's name": "zoË quill",
    "the author's GitHub account ID": ACCOUNT_ID,
}


@pytest.fixture(autouse=True)
def fake_identity(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    leaks._personal_re.cache_clear()
    monkeypatch.setattr(leaks, "personal_tokens", lambda: TOKENS)
    yield
    leaks._personal_re.cache_clear()


def slow_scan(text: str) -> list[tuple[str, int]]:
    """Each kind of leak with the line of its first match, by the patterns alone."""
    found = [
        (f"secret ({name})", m)
        for name, p in leaks.SECRET_PATTERNS.items()
        if (m := p.search(text))
    ]
    emails = (m for m in leaks.EMAIL_RE.finditer(text) if not leaks._email_allowed(m.group()))
    found += [("email address", m) for m in list(emails)[:1]]
    if m := leaks.NOREPLY_ID_RE.search(text):
        found.append(("GitHub account ID", m))
    personal: dict[str, re.Match[str]] = {}
    for m in leaks._personal_re().finditer(text):
        personal.setdefault(leaks._personal_of(m).label, m)
    found += personal.items()
    for kind, pattern in (
        ("account or organization ID", leaks.ACCOUNT_ID_RE),
        ("synced skills folder (account IDs)", leaks.SYNCED_FOLDER_RE),
        ("machine temp path", leaks.TMP_PATH_RE),
        ("home path", leaks.HOME_PATH_RE),
        ("machine hostname", leaks.LOCAL_HOST_RE),
    ):
        if m := pattern.search(text):
            found.append((kind, m))
    return sorted((kind, text.count("\n", 0, m.start()) + 1) for kind, m in found)


def fast_scan(text: str) -> list[tuple[str, int]]:
    return sorted((f.kind, f.line) for f in leaks.scan(text))


FILLER = "Ordinary words: a_b = c, x" + AT + "pytest.fixture /api v1.locale é 🙂. "


def places(leak: str) -> dict[str, str]:
    lines = (FILLER + "\n") * 50
    return {
        "alone": leak,
        "file start": f"{leak} then\n{lines}",
        "file end": f"{lines}then {leak}",
        "middle line": f"{lines}{leak}\n{lines}",
        # Around the block sizes a reader could use: nothing may be lost where blocks meet.
        "block edge": "".join(f"{'- ' * 2 ** (n - 1)} {leak} " for n in range(12, 18)),
        "very long line": f"{FILLER * 3_000} {leak} {FILLER * 3_000}",
        "JSON string": json.dumps({"text": f'a\n{leak}\t"{leak}" \'é'}),
        "JSON twice": json.dumps(json.dumps({"text": f"a\n{leak}\n"}, ensure_ascii=False)),
        "CRLF": f"one\r\n{leak}\r\ntwo",
    }


@pytest.mark.parametrize("kind", LEAKS)
def test_a_leak_is_found_wherever_it_sits(kind: str) -> None:
    for place, text in places(LEAKS[kind]).items():
        assert fast_scan(text) == slow_scan(text), place
        if place != "JSON string" and place != "JSON twice":  # escapes may change the value
            assert kind in {found for found, _ in fast_scan(text)}, place


def test_the_reported_line_is_the_leak_s_own() -> None:
    text = f"one\ntwo\n{LEAKS['email address']}\n{LEAKS['email address']}\n"

    assert leaks.find_leaks(text) == ["email address (line 3)"]


NEAR_MISSES = [
    "\\n" + AT + "pytest.fixture",
    "\\nn" + AT + "pytest.fixture",
    "a" + AT + "b.co" + AT + "c.com",
    "x" + AT + "example.com" + AT + "mail.example.net",
    "éTOKEN=" + "fake" * 5,
    "TO\u212aEN = " + "fa\u212ae" * 5,  # the Kelvin sign is a K to a case-insensitive pattern
    "API_KEY\n=" + "fake" * 5,
    "to" + "ken = " + "fake" * 3,
    "k\u0131rsis KIR\u017fIS K\u0130RSIS \u212airsis",
    "1" + ACCOUNT_ID,
    "/tmp",
    "/tmpfile /homepage /home/",
    "threading" + ".local",
    "x" + ".local.json",
]
PIECES = [
    *LEAKS.values(),
    *NEAR_MISSES,
    FILLER,
    "\n",
    "\\n",
    "\\",
    " ",
    '"',
    "=",
    AT,
    "/",
    "_",
    "é",
]


@pytest.mark.parametrize("text", NEAR_MISSES)
def test_a_near_miss_gets_the_patterns_own_verdict(text: str) -> None:
    assert fast_scan(text) == slow_scan(text)


def test_random_mixes_get_the_patterns_own_verdict() -> None:
    rng = random.Random(255)
    for _ in range(3_000):
        # Truncated pieces glued together: broken keys, half paths, odd neighbours.
        parts = [rng.choice(PIECES)[rng.choice([0, 0, 1]) :] for _ in range(rng.randint(1, 8))]
        text = "".join(parts)
        assert fast_scan(text) == slow_scan(text), ascii(text)


def test_the_redactor_still_replaces_what_the_patterns_match() -> None:
    for kind, leak in LEAKS.items():
        for place, text in places(leak).items():
            assert leaks.scan(leaks.redact_text(text)) == [], (kind, place)


def test_only_four_other_characters_match_an_ascii_letter() -> None:
    """The case-folded search rests on this: a new Unicode version must not add a fifth."""
    others = "".join(chr(c) for c in range(128, sys.maxunicode + 1))

    assert set(re.findall(r"(?i)[a-z]", others)) == set(leaks.ASCII_LOOKALIKES)
    assert {c for c in others if len(c.lower()) != 1} <= set(leaks.ASCII_LOOKALIKES)


def test_an_escaped_line_break_before_a_local_folder_is_not_a_hostname() -> None:
    assert leaks.find_leaks("ignore:\\n" + ".local/\\n.venv/") == []
    assert leaks.find_leaks("size\\t" + ".local 2932") == []


@pytest.mark.parametrize("before", ["", "\\n", "\\\\", "\n"])
def test_a_hostname_after_a_break_or_a_backslash_is_still_found(before: str) -> None:
    line = before.count("\n") + 1
    host = "Demo-MacBook-Pro" + ".local"

    assert leaks.find_leaks(before + host) == [f"machine hostname (line {line})"]
