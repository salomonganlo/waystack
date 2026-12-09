"""The session-log redactor hides any home path and machine hostname, not just this machine's.

The sample values are built at runtime so this file itself never holds a home path or a
`.local` hostname (the pre-commit leak scan would refuse it).
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.scratch_repo import PROJECT_ROOT, load_script

leaks = load_script("_leaks")
redact_logs = load_script("redact_logs")

SOMEONE = "jdoe-dev"
HOSTNAME = "Demo-MacBook-Pro" + ".local"
HOME_PATHS = [
    "/" + f"Users/{SOMEONE}/dev/waystack/app/main.py",
    "/" + f"home/{SOMEONE}/src/waystack",
    "\\/" + f"Users\\/{SOMEONE}\\/dev\\/waystack",  # as JSON escapes slashes
]


@pytest.mark.parametrize("path", HOME_PATHS)
def test_any_home_path_is_replaced(path: str) -> None:
    redacted = leaks.redact_text(f"cd {path} && ls")

    assert SOMEONE not in redacted
    assert leaks.find_leaks(redacted) == []


@pytest.mark.parametrize(
    "text",
    [
        f"ssh {HOSTNAME} uptime",
        f"The host is {HOSTNAME}.",
        f"The host is {HOSTNAME}.\nNext line",
        f'"Seen on {HOSTNAME}."',
    ],
)
def test_a_local_hostname_is_replaced(text: str) -> None:
    redacted = leaks.redact_text(text)

    assert "Demo-MacBook-Pro" not in redacted
    assert leaks.find_leaks(redacted) == []


@pytest.mark.parametrize("text", [f"cd {HOME_PATHS[0]}", f"host {HOSTNAME}", f"on {HOSTNAME}."])
def test_the_check_reports_a_home_path_or_hostname(text: str) -> None:
    assert leaks.find_leaks(text)


@pytest.mark.parametrize(
    "name",
    [
        "settings.local.json",
        ".claude/settings.local.json",
        ".env.local",
        "x.local.foo",
        "threading.local",
        "state = threading.local()",
        "Use threading.local.",
        "make_local.local()",
    ],
)
def test_file_and_python_names_are_not_hostnames(name: str) -> None:
    assert leaks.redact_text(name) == name
    assert leaks.find_leaks(name) == []


def test_a_redacted_log_holds_neither(tmp_path: Path) -> None:
    src = tmp_path / "in.jsonl"
    entry = {"type": "user", "cwd": HOME_PATHS[0], "host": HOSTNAME}
    src.write_text(json.dumps(entry) + "\n", encoding="utf-8")
    out = tmp_path / "out"

    redact_logs.redact_file(src, out / "log.jsonl")

    assert redact_logs.check_tree(out) == []
    assert SOMEONE not in (out / "log.jsonl").read_text(encoding="utf-8")


def test_the_committed_session_logs_hold_no_home_path_or_hostname() -> None:
    logs = PROJECT_ROOT / "agent-logs"
    offenders = [
        path.relative_to(PROJECT_ROOT).as_posix()
        for path in sorted(logs.rglob("*.jsonl"))
        if leaks.HOME_PATH_RE.search(text := path.read_text(encoding="utf-8", errors="replace"))
        or leaks.LOCAL_HOST_RE.search(text)
    ]

    assert offenders == []


NOREPLY = "@users.noreply.github.com"


@pytest.mark.parametrize("login", ["jdoe-dev", "<user>"])
def test_a_github_account_id_in_a_noreply_address_is_replaced(login: str) -> None:
    text = f"git config user.email 98765432+{login}{NOREPLY}"

    redacted = leaks.redact_text(text)

    assert "98765432" not in redacted
    assert f"<id>+{login}{NOREPLY}" in leaks.redact_text(f"98765432+{login}{NOREPLY}")
    assert leaks.find_leaks(text)
    assert leaks.find_leaks(redacted) == []


@pytest.mark.parametrize(
    "text", [f"12345678+username{NOREPLY}", f"<id>+login{NOREPLY}", f"login{NOREPLY}"]
)
def test_a_placeholder_noreply_address_is_kept(text: str) -> None:
    assert leaks.redact_text(text) == text
    assert leaks.find_leaks(text) == []


# On GitHub Actions the runtime identity is the CI machine's (`runner`, its home folder),
# not the developer's: using it made ordinary words such as "runner" leaks (#172).
CI_USER = "runner"


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """A fake runtime identity: no real user, home folder or git name is ever read."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("WAYSTACK_REDACT_EXTRA", raising=False)
    leaks.personal_tokens.cache_clear()
    leaks._personal_re.cache_clear()
    yield monkeypatch
    leaks.personal_tokens.cache_clear()
    leaks._personal_re.cache_clear()


def use_identity(monkeypatch: pytest.MonkeyPatch, user: str, git_name: str) -> None:
    monkeypatch.setenv("USER", user)
    monkeypatch.setenv("HOME", "/" + f"home/{user}")
    monkeypatch.setattr(leaks, "_git_identity", lambda: (git_name, ""))
    monkeypatch.setattr(leaks, "_os_account", lambda: user)


def test_on_github_actions_the_runner_identity_is_not_personal(
    identity: pytest.MonkeyPatch,
) -> None:
    identity.setenv("GITHUB_ACTIONS", "true")
    use_identity(identity, CI_USER, "Runner Bot")

    assert leaks.find_leaks("Run the test runner, then the bot.") == []


def test_on_github_actions_the_pattern_checks_stay_on(identity: pytest.MonkeyPatch) -> None:
    identity.setenv("GITHUB_ACTIONS", "true")
    use_identity(identity, CI_USER, "Runner Bot")

    assert leaks.find_leaks(HOME_PATHS[0]) == ["home path"]


def test_off_ci_the_developer_s_runtime_user_name_is_still_a_leak(
    identity: pytest.MonkeyPatch,
) -> None:
    use_identity(identity, "quillfeather", "Quill Feather")

    found = leaks.find_leaks("Written by quillfeather.")

    assert found == ["personal identifier (home path, username or name) (line 1)"]


# GITHUB_ACTIONS alone is one variable anyone can set: a local run that sets it (and even
# USER and HOME) still checks the developer's identity, since the account the process
# runs as is not the runner's (#249).
@pytest.mark.parametrize("spoofed", [{}, {"USER": CI_USER, "HOME": "/" + f"home/{CI_USER}"}])
def test_github_actions_set_on_a_developer_s_machine_does_not_silence_the_check(
    identity: pytest.MonkeyPatch, spoofed: dict[str, str]
) -> None:
    use_identity(identity, "quillfeather", "Quill Feather")
    identity.setenv("GITHUB_ACTIONS", "true")
    for name, value in spoofed.items():
        identity.setenv(name, value)

    found = leaks.find_leaks("Written by Quill Feather.")

    assert found == ["the author's name (line 1)"]
