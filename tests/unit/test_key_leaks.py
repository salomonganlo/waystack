"""Every kind of key the project uses is a leak, in each way a log or code quotes it (#255).

Every value is invented and built at runtime.
"""

import json
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from tests.scratch_repo import load_script

leaks = load_script("_leaks")

VALUE = "Fake0" * 6


def kinds(text: str) -> set[str]:
    return {finding.kind for finding in leaks.scan(text, personal=False)}


@pytest.mark.parametrize(
    ("key", "kind"),
    [
        ("tv" + "ly-" + VALUE, "secret (tavily-key)"),
        ("tv" + "ly-dev-" + VALUE, "secret (tavily-key)"),
        ("github" + "_pat_" + VALUE + "_" + VALUE, "secret (github-fine-grained-token)"),
        ("GOC" + "SPX-" + VALUE, "secret (google-oauth-secret)"),
    ],
)
@pytest.mark.parametrize("around", ["{}", "?tavilyApiKey={}&x=1", 'say \\"{}\\" twice', "a/{}/b"])
def test_a_key_with_its_own_prefix_is_found_anywhere(key: str, kind: str, around: str) -> None:
    text = around.format(key)

    assert kind in kinds(text)
    assert VALUE not in leaks.redact_text(text)


@pytest.mark.parametrize("times", range(4))
@pytest.mark.parametrize(
    "text",
    [
        f'client_secret: "{VALUE}"',
        f"client_secret: '{VALUE}'",
        f'"client_secret": "{VALUE}"',
        f'"clientSecret":"{VALUE}"',
        f'client_secret="{VALUE}"',
        f'"access_token" : "{VALUE}"',
        f"NAME_KEY='{VALUE}'",
        f'NAME_KEY = "{VALUE}"',
        f'"apiKey": "{VALUE}"',
        f"x-api-key: '{VALUE}'",
        f'private_key: "{VALUE}"',
        f'"secretKey": "{VALUE}"',
        f"signing-key = '{VALUE}'",
        f'access_key="{VALUE}"',
        f'DB_PASSWORD: "{VALUE}/+tail.end"',
    ],
)
def test_a_quoted_secret_is_found_and_redacted(text: str, times: int) -> None:
    for _ in range(times):
        text = json.dumps(text)[1:-1]

    assert kinds(text) & {"secret (quoted-secret)", "secret (assigned-secret)"}
    redacted = leaks.redact_text(text)
    assert "Fake0" not in redacted
    assert "tail" not in redacted
    assert kinds(redacted) == set()


@pytest.mark.parametrize(
    "text",
    [
        'client_secret: ""',
        "NAME_KEY=''",
        "TAVILY_API_KEY=",
        'client_secret: "test-key"',
        'client_secret: "your-client-secret-here"',
        "NAME_KEY='<your key from the console>'",
        'client_secret: "${CLIENT_SECRET_FROM_ENV}"',
        "tv" + "ly-YOUR_API_KEY",
        "tv" + "ly-...",
        "github" + "_pat_...",
        "GOC" + "SPX-your-secret",
        "`cache_key`: `Module.function_name_1`",
        'primary_key="waystack_dev_item"',
        'primary_key="developerSkillLevelId"',
        "sort_key: 'createdAtDescending2'",
        "PRIMARY_KEY = 'developerSkillLevel2'",
        "FOREIGN_KEY='developerSkillLevel2'",
        '"SORT_KEY": "createdAtDescending2"',
        "PARTITION_KEY: 'developerSkillLevel2'",
        "CACHE_KEY='linux-uv-lockfile-v2'",
        "cache-key: 'linux-uv-3.12-lockfile-v2'",
        'i18n_key="profile.goalHeading.title2"',
        "<Item key='skillProfileCard2Heading' />",
        'monkey = "Fake0Fake0Fake0Fake0"',
        'SECRET_NAME = r"[A-Z0-9_]+"',
    ],
)
def test_an_empty_value_or_a_placeholder_is_no_leak(text: str) -> None:
    assert kinds(text) == set()
    assert leaks.redact_text(text) == text


def test_the_env_template_is_clean() -> None:
    template = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")

    assert kinds(template) == set()


def test_the_redactor_reads_the_secret_s_name_in_the_json_keys(tmp_path: Path) -> None:
    source, target = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    source.write_text(json.dumps({"client_secret": VALUE, "n": 1}) + "\n", encoding="utf-8")

    load_script("redact_logs").redact_file(source, target)

    entry = json.loads(target.read_text(encoding="utf-8"))
    assert entry == {"client_secret": "<secret:quoted-secret>", "n": 1}
