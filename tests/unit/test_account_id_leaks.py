"""Account and organization IDs never reach the public logs, however they are quoted (#255).

Every ID here is invented and built at runtime.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import load_script

leaks = load_script("_leaks")

ACCOUNT = "-".join(["abcd1234", "0000", "4000", "8000", "0123456789ab"])
ORGANIZATION = "-".join(["12345678", "aaaa", "4bbb", "8ccc", "dddddddddddd"])
SYNCED = f"~/.claude/skills/synced/{ACCOUNT}_{ORGANIZATION}/chrome-browser"
LABELLED = "account or organization ID"
FOLDER = "synced skills folder (account IDs)"


def escaped(text: str, times: int) -> str:
    """`text` as it reads inside that many nested JSON strings."""
    for _ in range(times):
        text = json.dumps(text)[1:-1]
    return text


def kinds(text: str) -> list[str]:
    return [finding.kind for finding in leaks.scan(text, personal=False)]


@pytest.mark.parametrize("times", range(4))
@pytest.mark.parametrize(
    "text",
    [
        f'"accountUuid": "{ACCOUNT}"',
        f'"accountUuid":"{ACCOUNT}","x":1',
        f'"organizationUuid": "{ORGANIZATION}"',
        f'"account_uuid": "{ACCOUNT}"',
        f"organization_id = '{ORGANIZATION}'",
        f"ORGANIZATION_ID={ORGANIZATION}",
        f"organisationId: {ORGANIZATION}",
        f"accountID={ACCOUNT}",
        f"account-uuid: {ACCOUNT}",
        f"Account UUID: {ACCOUNT}",
        f"**Organization ID:** `{ORGANIZATION}`",
        f"org_id: {ORGANIZATION}",
        f"orgId={ORGANIZATION}",
        f"account_id: {ACCOUNT.upper()}",
        f"account_id: {ACCOUNT.replace('-', '')}",
        f'"account": {{"uuid": "{ACCOUNT}"}}',
        f'"organization":{{"id":"{ORGANIZATION}"}}',
        f'"organization": {{"name": "Example", "id": "{ORGANIZATION}"}}',
        f'"account": {{\n  "uuid": "{ACCOUNT}"\n}}'.replace("\n", "\\n"),
        f'"organizations": [{{"uuid": "{ORGANIZATION}"}}]',
        f'"account": {{"uuid": "{ACCOUNT}", "id": "{ORGANIZATION}"}}',
        f'"organizations": ["{ORGANIZATION}"]',
        f'"accountUuids": ["{ACCOUNT}", "{ORGANIZATION}"]',
        f"GET https://api.example.com/api/organizations/{ORGANIZATION}/usage",
        # Only a part of the ID, as a `cut -c1-10` or a table shows it.
        f'"accountUuid":"{ACCOUNT[:8]}"',
        f'"accountUuid":"{ACCOUNT[:10]}\nnext',
        f'"organizationUuid":"{ORGANIZATION[:8]}"',  # digits only
        f"organization id: {ORGANIZATION[:13]}…",
        f"account id: {ACCOUNT[:8]}",
    ],
)
def test_a_labelled_id_is_found_and_redacted(text: str, times: int) -> None:
    text = escaped(text, times)

    assert kinds(text) == [LABELLED]
    redacted = leaks.redact_text(text)
    assert "<id>" in redacted
    assert kinds(redacted) == []
    for value in (ACCOUNT, ORGANIZATION):
        assert value[:8] not in redacted.lower()


def test_only_the_id_is_replaced() -> None:
    text = escaped(f'{{"accountUuid": "{ACCOUNT}", "note": "kept"}}', 2)

    assert leaks.redact_text(text) == escaped('{"accountUuid": "<id>", "note": "kept"}', 2)


@pytest.mark.parametrize(
    ("text", "redacted"),
    [
        (SYNCED, "~/.claude/skills/synced/<id>/chrome-browser"),
        (escaped(SYNCED.replace("/", "\\/"), 1), None),
        (f"skills/synced/{ACCOUNT}", "skills/synced/<id>"),
        (f"skills/synced/{ACCOUNT}_{ORGANIZATION[:10]}", "skills/synced/<id>"),
        (f"skills/synced/{ACCOUNT[:8]}", "skills/synced/<id>"),
        (f"-claude-skills-synced-{ACCOUNT}-{ORGANIZATION}-x", "-claude-skills-synced-<id>-x"),
        (f"total 0\n{ACCOUNT}_{ORGANIZATION}\n", "total 0\n<id>\n"),  # what `ls` prints
    ],
)
def test_the_synced_skills_folder_is_found_and_redacted(text: str, redacted: str | None) -> None:
    assert kinds(text) == [FOLDER]
    result = leaks.redact_text(text)
    assert ACCOUNT[:8] not in result
    assert ORGANIZATION[:8] not in result
    assert redacted is None or result == redacted


@pytest.mark.parametrize(
    "text",
    [
        f'"uuid": "{ACCOUNT}"',
        f'"sessionId": "{ACCOUNT}"',
        f"~/.claude/projects/x/{ACCOUNT}.jsonl",
        f"{ACCOUNT} {ORGANIZATION}",
        f"- Active account: true, uuid: {ACCOUNT}",
        "account_id: UUID",
        "accountUuid: <id>",
        "account_id: Mapped[str] = mapped_column()",
        'ACCOUNT_ID = "98765432"',  # an invented GitHub account ID in the tests
        "account_id=123456789012",
        "account id: 2026-12-25",
        "organization ID: required",
        "border_id: " + ACCOUNT,
        f'"account": {{"name": "Example"}}, "uuid": "{ACCOUNT}"',
        f'"account": {{"name": "Example", "session_id": "{ACCOUNT}"}}',
        '"organization": {"login": "example", "id": 12345678}',
        "/organizations/new",
        '"organizations": ["example"]',
        f'"accounts": [], "uuids": ["{ACCOUNT}"]',
        "synced/20261225/x",
        "synced/20261225-1/x",
        "account_id: " + "ab12" * 16,  # a hash
        f"synced/{'README'}.md",
    ],
)
def test_other_ids_are_no_leak(text: str) -> None:
    assert kinds(text) == []
    assert leaks.redact_text(text) == text


@pytest.mark.parametrize("filler", [" ", "\\\\", "\\\\ ", "*", '"'])
def test_a_long_run_after_a_label_is_read_in_linear_time(filler: str) -> None:
    """Quadratic time would take minutes here, linear time some milliseconds."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import _leaks\n"
        "run = sys.argv[2] * 200_000\n"
        "for label in ('accountUuid', 'accountUuid:', 'account: {', 'account', 'client_secret:'):\n"
        "    _leaks.redact_text(label + run + 'x')\n"
        "    _leaks.scan(label + run + 'x')\n"
        "_leaks.scan('client_secret: \"' + 'a' * 200_000)\n"
    )
    command = [sys.executable, "-c", code, str(PROJECT_ROOT / "scripts"), filler]

    subprocess.run(command, check=True, timeout=60)


def test_the_redactor_reads_the_label_in_the_json_keys(tmp_path: Path) -> None:
    """A key and its value are separate strings in a parsed entry."""
    entry = {"text": "kept", "data": {"organization_id": ORGANIZATION, "account_ids": 3}}
    source, target = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    source.write_text(json.dumps(entry) + "\n", encoding="utf-8")

    load_script("redact_logs").redact_file(source, target)

    assert json.loads(target.read_text(encoding="utf-8")) == {
        "text": "kept",
        "data": {"organization_id": "<id>", "account_ids": 3},
    }


def test_committed_logs_are_redacted_in_place(tmp_path: Path) -> None:
    clean = '{"type": "user", "text": "é kept"}\n'
    leaking = json.dumps({"text": f'cat: "accountUuid":"{ACCOUNT}"'}) + "\n"
    log, untouched = tmp_path / "a" / "log.jsonl", tmp_path / "clean.jsonl"
    log.parent.mkdir()
    log.write_text(clean + leaking + clean, encoding="utf-8")
    untouched.write_text(clean, encoding="utf-8")
    before = untouched.stat().st_mtime_ns

    assert load_script("redact_logs").main(["--in-place", str(tmp_path)]) == 0

    lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines == [clean, leaking.replace(ACCOUNT, "<id>"), clean]
    assert untouched.stat().st_mtime_ns == before
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["a", "clean.jsonl", "log.jsonl"]


def test_a_log_that_would_lose_a_line_is_left_alone(tmp_path: Path) -> None:
    log = tmp_path / "log.jsonl"
    text = json.dumps({"type": "file-history-snapshot"}) + f'\n{{"accountUuid": "{ACCOUNT}"}}\n'
    log.write_text(text, encoding="utf-8")

    with pytest.raises(ValueError, match="lines"):
        load_script("redact_logs").main(["--in-place", str(log)])

    assert log.read_text(encoding="utf-8") == text
