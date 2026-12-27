"""Hosted mode refuses to start with an unsafe configuration, and names every problem at once."""

import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app import config, hosting
from app.config import PROJECT_ROOT, AppMode, Settings
from app.domain.budget import Budget
from app.envcheck import main as check_env
from app.hosting import UnsafeConfiguration
from app.main import create_app
from tests.conftest import CsrfTestClient, isolated_settings

LONG_SECRET = "test-key-" * 4
SAFE: dict[str, Any] = {
    "app_mode": "hosted",
    "database_url": "postgresql://example.com/waystack?password=test-password",
    "session_secret": SecretStr(LONG_SECRET),
    "session_https_only": True,
    "allowed_hosts": "waystack.example.com, www.waystack.example.com",
    "public_url": "https://waystack.example.com",
    "oidc_issuer": "https://auth.example.com/oidc",
    "oidc_client_id": "waystack-web",
    "oidc_client_secret": SecretStr("test-secret"),
    "mcp_public_url": "https://api.waystack.example.com/mcp",
    "logto_management_app_id": "waystack-server",
    "logto_management_app_secret": SecretStr("test-secret"),
}


def refusal(**changes: Any) -> str:
    with pytest.raises(UnsafeConfiguration) as refused:
        create_app(isolated_settings(**{**SAFE, **changes}))
    return str(refused.value)


def test_local_mode_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_MODE", raising=False)
    assert isolated_settings().app_mode is AppMode.LOCAL

    monkeypatch.setenv("APP_MODE", "")
    assert isolated_settings().app_mode is AppMode.LOCAL


def test_an_unknown_mode_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_MODE", "production")

    with pytest.raises(ValidationError, match="'local' or 'hosted'"):
        isolated_settings()


def test_a_complete_hosted_configuration_is_accepted() -> None:
    assert hosting.startup_problems(isolated_settings(**SAFE)) == []


def test_hosted_mode_refuses_a_site_budget_beyond_the_decided_one() -> None:
    assert "\n- SITE_BUDGET_YEAR_USD " in refusal(site_budget_year_usd="800")


def test_a_bare_hosted_mode_names_every_problem_at_once() -> None:
    with pytest.raises(UnsafeConfiguration) as refused:
        create_app(isolated_settings(app_mode="hosted", langsmith_tracing=True))

    message = str(refused.value)
    for name in (
        "DATABASE_URL",
        "SESSION_SECRET",
        "SESSION_HTTPS_ONLY",
        "ALLOWED_HOSTS",
        "PUBLIC_URL",
        "OIDC_ISSUER",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "LOGTO_MANAGEMENT_APP_ID",
        "LOGTO_MANAGEMENT_APP_SECRET",
        "LANGSMITH_TRACING",
    ):
        assert message.count(f"\n- {name} ") == 1


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        ({"database_url": "sqlite:////data/waystack.db"}, "DATABASE_URL"),
        ({"database_url": isolated_settings().database_url}, "DATABASE_URL"),  # left unset
        ({"database_url": "test-password, not a url"}, "DATABASE_URL"),
        # The host is forgotten, so SQLAlchemy reads the password as a port and quotes it.
        ({"database_url": "postgresql://waystack:test-password/waystack"}, "DATABASE_URL"),
        ({"session_secret": None}, "SESSION_SECRET"),
        ({"session_secret": SecretStr("test-key")}, "SESSION_SECRET"),
        ({"session_secret": SecretStr("test-key" + " " * 40)}, "SESSION_SECRET"),
        ({"session_https_only": False}, "SESSION_HTTPS_ONLY"),
        ({"public_url": None}, "PUBLIC_URL"),
        ({"public_url": "http://waystack.example.com"}, "PUBLIC_URL"),
        ({"public_url": "https://waystack.example.com/"}, "PUBLIC_URL"),
        ({"public_url": "https://waystack.example.com:8443"}, "PUBLIC_URL"),
        ({"public_url": "https://other.example.com"}, "PUBLIC_URL"),
        ({"oidc_issuer": None}, "OIDC_ISSUER"),
        ({"oidc_issuer": "http://auth.example.com/oidc"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://localhost/oidc"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://127.0.0.1/oidc"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://auth.example.com/oidc?a=b"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://test-user:test-password@example.com"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://[broken"}, "OIDC_ISSUER"),
        ({"oidc_issuer": "https://auth.example.com/other"}, "OIDC_ISSUER"),  # not a Logto's
        ({"oidc_client_id": " "}, "OIDC_CLIENT_ID"),
        ({"logto_management_app_id": None}, "LOGTO_MANAGEMENT_APP_ID"),
        ({"logto_management_app_secret": SecretStr(" ")}, "LOGTO_MANAGEMENT_APP_SECRET"),
        ({"oidc_client_secret": None}, "OIDC_CLIENT_SECRET"),
        ({"oidc_client_secret": SecretStr(" ")}, "OIDC_CLIENT_SECRET"),
        ({"langsmith_tracing": True}, "LANGSMITH_TRACING"),
        ({"tavily_api_url": "https://tavily.example.com"}, "TAVILY_API_URL"),
        ({"tavily_api_url": "http://api.tavily.com"}, "TAVILY_API_URL"),
        ({"tavily_api_url": "https://api.tavily.com/v2"}, "TAVILY_API_URL"),
        ({"site_budget_year_usd": "800"}, "SITE_BUDGET_YEAR_USD"),
        ({"site_budget_month_usd": "8.01"}, "SITE_BUDGET_MONTH_USD"),
        ({"site_budget_day_usd": "0.81"}, "SITE_BUDGET_DAY_USD"),
        ({"site_budget_year_usd": "5"}, "SITE_BUDGET_DAY_USD,"),  # less than a month's 8
        ({"ai_allowance_day_usd": "0.36"}, "AI_ALLOWANCE_DAY_USD"),
        ({"ai_allowance_day_usd": "0.1", "site_budget_day_usd": "0.05"}, "AI_ALLOWANCE_*"),
        ({"llm_model": "claude-unpriced"}, "LLM_MODEL"),
        ({"llm_fallbacks": "openai:gpt-x"}, "LLM_MODEL"),
    ],
)
def test_each_unsafe_setting_alone_is_refused(changes: dict[str, Any], name: str) -> None:
    message = refusal(**changes)

    assert f"\n- {name} " in message
    assert message.count("\n- ") == 1
    assert "test-" not in message


def test_hosted_mode_never_starts_without_a_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DECIDED", Budget())  # what an unset amount falls back to

    message = refusal()

    assert message.count("\n- ") == 1
    assert "\n- SITE_BUDGET_* and AI_ALLOWANCE_* must all have an amount" in message


def test_a_lower_budget_and_a_free_local_model_are_fine() -> None:
    settings = isolated_settings(
        **SAFE, site_budget_day_usd="0.5", llm_fallbacks="ollama:llama-test"
    )

    assert hosting.startup_problems(settings) == []


@pytest.mark.parametrize(
    "address",
    [
        "postgresql+psycopg://waystack_developer:local-developer@localhost:54329/waystack_dev",
        "postgresql://waystack_developer:local-developer@127.0.0.1:54329/waystack_dev",
        "postgresql+psycopg://waystack_developer:local-developer@127.0.0.1:54329/waystack_dev?",
        "postgresql://waystack_developer:x@127.0.0.1:54329/waystack_dev?sslmode=prefer",
        "postgresql:///waystack?host=127.0.0.1&port=54329&user=waystack_developer",
        "postgresql://db.example.com/waystack?user=site&password=local-developer",
        "postgresql://db.example.com/waystack?user=site&password=local%2Ddeveloper",
        "postgresql://site:local%2Ddeveloper@example.com/waystack",
        "postgresql://site:%6cocal-agent@example.com/waystack",
        "postgresql://site:first-start-only@example.com/waystack",
        "postgresql://waystack%5Fagent:x@example.com/waystack",
        "postgresql://site:x@example.com/waystack_agent",
        "postgresql://site:x@example.com/waystack%5Fdev",
        "postgresql://site:x@example.com/waystack?dbname=waystack_agent",
        "postgresql://site:x@example.com/other?dbname=user%3Dwaystack_agent",
    ],
)
def test_the_public_local_role_password_or_database_is_refused_however_it_is_spelt(
    address: str,
) -> None:
    message = refusal(database_url=address)

    assert message.count("\n- ") == 1
    assert "\n- DATABASE_URL " in message
    assert not any(password in message for password in ("local-", "first-start", "%2D", "%6c"))


def test_without_a_name_there_is_no_address_either() -> None:
    message = refusal(allowed_hosts=" , ")

    assert "\n- ALLOWED_HOSTS " in message
    assert "\n- PUBLIC_URL " in message


def test_the_sites_own_server_may_run_on_the_same_machine() -> None:
    settings = isolated_settings(
        **{**SAFE, "database_url": "postgresql://waystack_site:test-password@localhost/waystack"}
    )

    assert hosting.startup_problems(settings) == []


def test_every_role_password_and_database_of_the_local_server_is_known_as_public() -> None:
    compose = (PROJECT_ROOT / "compose.postgres.yaml").read_text()
    passwords = re.findall(r"PASSWORD '(.+?)'|POSTGRES_PASSWORD: (\S+)", compose)
    values = {
        *(quoted or plain for quoted, plain in passwords),
        *re.findall(r"CREATE (?:ROLE|DATABASE) (\w+)", compose),
    }

    assert len(values) == 8
    assert all(map(hosting.is_public_local, values))


@pytest.mark.parametrize(
    "host",
    [
        "*",
        "*.example.com",
        "https://waystack.example.com",
        "waystack.example.com:443",
        "waystack.example.com/api",
        "localhost",
        "127.0.0.1",
        "[::1]",
    ],
)
def test_only_full_public_names_are_allowed_hosts(host: str) -> None:
    assert "\n- ALLOWED_HOSTS " in refusal(allowed_hosts=f"waystack.example.com,{host}")


@pytest.mark.parametrize("name", hosting.HOSTED_ONLY)
def test_local_mode_refuses_hosted_settings_so_a_forgotten_mode_is_noticed(name: str) -> None:
    with pytest.raises(UnsafeConfiguration, match="APP_MODE") as refused:
        create_app(isolated_settings(**{name: SAFE[name]}))

    assert f"\n- {name.upper()} " in str(refused.value)
    assert "test-" not in str(refused.value)


def test_hosted_mode_answers_only_to_the_configured_names(tmp_path: Path) -> None:
    client = CsrfTestClient(create_app(isolated_settings(**SAFE)))  # no lifespan: no database

    def status(host: str) -> int:
        return client.get("/no-such-file", headers={"host": host}).status_code

    assert status("waystack.example.com") == 404  # let in: there is nothing at this address
    assert status("WWW.waystack.example.com:443") == 404
    for other in ("localhost", "127.0.0.1:8000", "api.waystack.example.com", "example.com"):
        assert status(other) == 400


def test_hosted_mode_does_not_publish_the_api_docs() -> None:
    client = CsrfTestClient(create_app(isolated_settings(**SAFE)))

    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path, headers={"host": "waystack.example.com"}).status_code == 404


def test_local_mode_keeps_the_api_docs(client: CsrfTestClient) -> None:
    assert client.get("/docs").status_code == 200


def start(tmp_path: Path, **environment: str) -> subprocess.CompletedProcess[str]:
    """Import the app as a server does, in a folder without an env file."""
    return subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,
        env={"PYTHONPATH": str(PROJECT_ROOT), **environment},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_refused_start_prints_the_message_alone(tmp_path: Path) -> None:
    refused = start(
        tmp_path,
        APP_MODE="hosted",
        SESSION_SECRET="test-key",
        DATABASE_URL="mysql://example.com/waystack?password=test-password",
    )

    assert refused.returncode != 0
    assert "DATABASE_URL" in refused.stderr
    assert "SESSION_SECRET" in refused.stderr
    assert "Traceback" not in refused.stderr
    assert "test-" not in refused.stdout + refused.stderr


def test_an_invalid_setting_never_shows_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pydantic quotes the whole input, secrets included, when a cross-field check fails."""
    monkeypatch.setenv("SESSION_SECRET", "test-key")
    monkeypatch.setenv("LLM_DEADLINE_SECONDS", "1")

    with pytest.raises(ValidationError) as refused:
        isolated_settings()

    assert "test-key" not in str(refused.value)


def test_check_env_reports_what_the_app_would_refuse(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("APP_MODE", "hosted")

    assert check_env() != 0
    assert "SESSION_SECRET" in capsys.readouterr().err


MCP_SETTINGS = ("app_mode", "database_url", "oidc_issuer", "mcp_public_url")


def mcp_settings(**changes: Any) -> Settings:
    return isolated_settings(**{**{name: SAFE[name] for name in MCP_SETTINGS}, **changes})


def test_the_mcp_process_needs_no_secret_but_the_databases() -> None:
    hosting.check_mcp_startup(mcp_settings())


@pytest.mark.parametrize(
    ("changes", "name"),
    [
        ({"app_mode": "local"}, "APP_MODE"),
        ({"database_url": "sqlite:///waystack.db"}, "DATABASE_URL"),
        ({"oidc_issuer": "http://auth.example.com/oidc"}, "OIDC_ISSUER"),
        ({"oidc_issuer": None}, "OIDC_ISSUER"),
        *(
            ({"mcp_public_url": address}, "MCP_PUBLIC_URL")
            for address in (
                None,
                "http://api.waystack.example.com/mcp",
                "https://api.waystack.example.com",
                "https://api.waystack.example.com/mcp/",
                "https://api.waystack.example.com/mcp?a=b",
                "https://api.waystack.example.com:8000/mcp",
                "https://*.example.com/mcp",
                "https://localhost/mcp",
                "https://API.waystack.example.com/mcp",  # tokens name it in one spelling only
            )
        ),
    ],
)
def test_the_mcp_process_refuses_an_unsafe_setting(changes: dict[str, Any], name: str) -> None:
    with pytest.raises(UnsafeConfiguration) as refused:
        hosting.check_mcp_startup(mcp_settings(**changes))

    assert str(refused.value).count("\n- ") == 1
    assert f"\n- {name} " in str(refused.value)


def start_mcp(tmp_path: Path, port: int, **environment: str) -> subprocess.Popen[str]:
    """The documented command, in a folder without an env file."""
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "--factory", "app.mcp.hosted:serve", f"--port={port}"],
        cwd=tmp_path,
        env={"PYTHONPATH": str(PROJECT_ROOT), **environment},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_the_mcp_process_starts_and_asks_for_a_token(tmp_path: Path) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    process = start_mcp(tmp_path, port, **{name.upper(): SAFE[name] for name in MCP_SETTINGS})
    try:
        assert process.stdout is not None
        started = any("Uvicorn running" in line for line in process.stdout)
        assert started
        answer = httpx.post(
            f"http://127.0.0.1:{port}/mcp", headers={"Host": "api.waystack.example.com"}
        )
        assert answer.status_code == 401
    finally:
        process.terminate()
        process.communicate(timeout=30)


def test_a_refused_mcp_process_prints_the_message_alone(tmp_path: Path) -> None:
    process = start_mcp(tmp_path, 0, APP_MODE="hosted")
    printed, _ = process.communicate(timeout=60)

    assert process.returncode != 0
    assert "MCP_PUBLIC_URL" in printed
    assert "Traceback" not in printed
