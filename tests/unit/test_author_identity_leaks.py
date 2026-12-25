"""The leak checks also look for the author's own git identity, read from `git config` (#228).

Every identity here is invented and set in a scratch repo, with a fake home folder and no
global or system git config, so no real name, email or path is ever read or printed. The
noreply address is built at runtime: written out, the leak scan would refuse this file.
"""

import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest

from tests.scratch_repo import init_repo, load_script

NAME = "Jane Example"
EMAIL = "jane@example.com"
ACCOUNT_ID, LOGIN = "98765432", "jane-example"
NOREPLY = f"{ACCOUNT_ID}+{LOGIN}" + "@users.noreply.github.com"


@dataclass
class Scripts:
    repo: Path
    leaks: ModuleType
    scan_staged: ModuleType
    redact_logs: ModuleType

    def set_identity(self, name: str, email: str) -> None:
        for key, value in (("user.name", name), ("user.email", email)):
            subprocess.run(["git", "config", key, value], cwd=self.repo, check=True)
        self.leaks.personal_tokens.cache_clear()
        self.leaks._personal_re.cache_clear()

    def stage(self, rel: str, text: str) -> None:
        (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / rel).write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", rel], cwd=self.repo, check=True)


@pytest.fixture
def scripts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Scripts]:
    """Fresh script modules in a scratch repo whose only git identity is the fake one."""
    home = tmp_path / "home" / "fakeuser"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USER", "fakeuser")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("WAYSTACK_REDACT_EXTRA", raising=False)
    repo = init_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    # Loaded after the environment is set, so their caches hold only the fake identity.
    leaks = load_script("_leaks")
    load_script("check_leaks")  # the two scripts below import it, with these `_leaks`
    yield Scripts(repo, leaks, load_script("scan_staged"), load_script("redact_logs"))
    leaks.personal_tokens.cache_clear()
    leaks._personal_re.cache_clear()


def test_the_pre_commit_scan_flags_the_author_email_without_printing_it(
    scripts: Scripts, capsys: pytest.CaptureFixture[str]
) -> None:
    scripts.set_identity(NAME, EMAIL)
    scripts.stage("notes.md", f"# Notes\nMail {EMAIL} for access.\n")

    status = scripts.scan_staged.main(scripts.repo)

    err = capsys.readouterr().err
    assert status == 1
    assert "notes.md: the author's email (line 2)" in err
    assert EMAIL not in err


@pytest.mark.parametrize(
    ("line", "label", "value"),
    [
        (
            f"See https://avatars.githubusercontent.com/u/{ACCOUNT_ID}",
            "GitHub account ID",
            ACCOUNT_ID,
        ),
        (f"Pushed by {LOGIN} on Monday.", "GitHub login", LOGIN),
        ("Reviewed by Jane.", "name", "Jane"),
    ],
)
def test_the_pre_commit_scan_flags_each_part_of_a_noreply_identity(
    scripts: Scripts, capsys: pytest.CaptureFixture[str], line: str, label: str, value: str
) -> None:
    scripts.set_identity(NAME, NOREPLY)
    scripts.stage("app/notes.py", f'"""Notes."""\n\n# {line}\n')

    status = scripts.scan_staged.main(scripts.repo)

    err = capsys.readouterr().err
    assert status == 1
    assert f"app/notes.py: the author's {label} (line 3)" in err
    assert value not in err


def test_the_log_check_flags_the_author_without_printing_them(
    scripts: Scripts, capsys: pytest.CaptureFixture[str]
) -> None:
    scripts.set_identity(NAME, NOREPLY)
    logs = scripts.repo / "agent-logs"
    logs.mkdir()
    (logs / "session.jsonl").write_text(
        '{"type": "user"}\n' + f'{{"type": "user", "text": "I am {LOGIN}, ID {ACCOUNT_ID}"}}\n',
        encoding="utf-8",
    )

    status = scripts.redact_logs.main(["--check", str(logs)])

    err = capsys.readouterr().err
    assert status == 1
    assert "the author's GitHub login (line 2)" in err
    assert "the author's GitHub account ID (line 2)" in err
    assert LOGIN not in err
    assert ACCOUNT_ID not in err


@pytest.mark.parametrize(
    "text",
    [
        "12345678+username@users.noreply.github.com",
        "<id>+<user>@users.noreply.github.com",
        "cd ~/dev/waystack as <user> (<name>)",
        f"Build {ACCOUNT_ID}1 of commit a{ACCOUNT_ID}f",  # inside a longer number or hash
    ],
)
def test_the_placeholders_still_pass(scripts: Scripts, text: str) -> None:
    scripts.set_identity(NAME, NOREPLY)

    assert scripts.leaks.find_leaks(text) == []


def test_the_redactor_removes_the_author_identity(scripts: Scripts) -> None:
    scripts.set_identity(NAME, NOREPLY)
    src = scripts.repo / "raw.jsonl"
    text = f"{NAME} <{NOREPLY}> is {LOGIN}, ID {ACCOUNT_ID}; mail {EMAIL}"
    src.write_text(f'{{"type": "user", "text": "{text}"}}\n', encoding="utf-8")
    out = scripts.repo / "agent-logs"

    scripts.redact_logs.redact_file(src, out / "session.jsonl")

    redacted = (out / "session.jsonl").read_text(encoding="utf-8")
    assert "<name> <<id>+<user>@users.noreply.github.com> is <user>, ID <id>" in redacted
    assert scripts.redact_logs.check_tree(out) == []


def test_a_non_noreply_author_email_is_redacted(scripts: Scripts) -> None:
    scripts.set_identity(NAME, EMAIL)

    assert scripts.leaks.redact_text(f"mail {EMAIL} now") == "mail <email> now"


def test_on_github_actions_the_runner_s_git_identity_is_not_a_leak(
    scripts: Scripts, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(scripts.leaks, "_os_account", lambda: "runner")
    scripts.set_identity("Runner Bot", "runner@example.com")

    assert scripts.leaks.find_leaks("The runner bot mails runner@example.com.") == []


# Case-insensitive matching pairs a few ASCII letters with other characters (long s,
# dotless and dotted i, the Kelvin sign) whose lower case is not the token's.
@pytest.mark.parametrize(
    ("token", "text"),
    [
        ("Jessica", "hello Je\N{LATIN SMALL LETTER LONG S}sica"),
        ("Jessica", "hello Jess\N{LATIN SMALL LETTER DOTLESS I}ca"),
        ("Jessica", "hello Jess\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}ca"),
        ("Kirk", "hello \N{KELVIN SIGN}irk"),
    ],
)
def test_a_case_folded_match_is_still_redacted_and_reported(
    scripts: Scripts, monkeypatch: pytest.MonkeyPatch, token: str, text: str
) -> None:
    monkeypatch.setenv("WAYSTACK_REDACT_EXTRA", token)
    scripts.set_identity(NAME, EMAIL)

    assert scripts.leaks.redact_text(text) == "hello <redacted>"
    assert scripts.leaks.find_leaks(text) == [
        "personal identifier (home path, username or name) (line 1)"
    ]
