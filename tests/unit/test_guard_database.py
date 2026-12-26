"""The PreToolUse hook that keeps an agent's alembic, seed and app commands off the
developer's `waystack-dev.db` (D34)."""

import ast
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app.config import PROJECT_ROOT

HOOK = PROJECT_ROOT / ".claude" / "hooks" / "guard_database.py"
AGENT = "DATABASE_URL=sqlite:///waystack-agent.db"


def run_hook(command: str, env_url: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin"}
    if env_url is not None:
        env["DATABASE_URL"] = env_url
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


@pytest.mark.parametrize(
    "command",
    [
        "uv run alembic upgrade head",
        "uv run alembic revision --autogenerate -m x",
        "uv run python scripts/seed_demo.py --yes",
        "uv run python scripts/migrate.py",
        "uv run python scripts/ai_spending.py",
        "uv run python scripts/deletion_records.py --save deletions.jsonl",
        "uv run fastapi dev app/main.py",
        "uv run fastapi run app/main.py",
        "uv run uvicorn app.main:app",
        "make dev",
        "make seed && make migrate",
        "cd x && uv run alembic upgrade head",
        "DATABASE_URL=sqlite:///waystack-dev.db uv run alembic upgrade head",
        "DATABASE_URL=sqlite:////abs/waystack.db uv run alembic upgrade head",
        'DATABASE_URL="" uv run alembic upgrade head',
        "export DATABASE_URL=sqlite:///waystack-dev.db; uv run fastapi dev app/main.py",
        "uv run --with y --python 3.12 --directory . alembic upgrade head",
        "uv run --env-file vars.txt alembic upgrade head",
        "uv run alembic -c alembic.ini upgrade head",
        "uv run alembic -x data=1 -n main upgrade head",
        "uv run python -m scripts.seed_demo --yes",
        "uv run python -m scripts.migrate",
        "uv run python -m scripts.ai_spending",
        "uv run python -m evals.goal_interpretation",
        "PYTHONPATH=. uv run python evals/goal_interpretation.py",
        "uv run python -u scripts/seed_demo.py --yes",
        'bash -c "uv run alembic upgrade head"',
        "sh -c 'make dev'",
        "echo ok\nuv run alembic upgrade head",
    ],
)
def test_a_command_on_the_dev_database_or_none_is_blocked(command: str) -> None:
    result = run_hook(command)

    assert result.returncode == 2
    assert "waystack-agent.db" in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize(
    "command",
    [
        f"{AGENT} uv run alembic upgrade head",
        f"{AGENT} uv run python scripts/seed_demo.py --yes --configured-database",
        f"{AGENT} uv run fastapi dev app/main.py",
        f"{AGENT} make migrate",
        f"{AGENT} uv run python scripts/ai_spending.py",
        f"{AGENT} uv run python -m evals.goal_interpretation",
        f"export {AGENT}; uv run alembic upgrade head",
        f"env {AGENT} uv run alembic heads",
        "DATABASE_URL=sqlite:////tmp/scratch.db uv run alembic upgrade head",
        "uv run pytest -m 'not wip'",
        "uv run alembic heads",
        "uv run alembic check --help",
        "make -n dev",
        "make -n migrate",
        "make test",
        "git status",
        "cat scripts/migrate.py",
        "cat scripts/ai_spending.py",
        "uv run ruff check",
        "grep -rn alembic app",
        "ls migrations",
        f"{AGENT} uv run --env-file vars.txt --directory . alembic -c alembic.ini upgrade head",
        f'bash -c "{AGENT} uv run alembic upgrade head"',
        'git commit -m "Run make dev, then uv run alembic upgrade head"',
        "git commit -F - <<'MSG'\nDocument it\n\nmake dev; uv run alembic upgrade head\nMSG",
        "git commit -m \"$(cat <<'EOF'\nSubject\n\nmake dev && make seed\nEOF\n)\"",
        'gh pr create --body "Run uv run alembic upgrade head\nand make seed"',
        "cat <<EOF\nmake dev\nuv run alembic upgrade head\nEOF",
    ],
)
def test_other_commands_pass(command: str) -> None:
    assert run_hook(command).returncode == 0


READS = [
    "uv run alembic current",
    "uv run alembic check",
    "uv run alembic ensure_version",
    "uv run alembic show current",
    "uv run alembic edit current",
    "uv run alembic history --indicate-current",
    "uv run alembic history --ind",
    "uv run alembic history -vi",
    "uv run alembic history -r current:head",
    "uv run alembic history -rcurrent:",
    "uv run python -m alembic current",
    "echo $(uv run alembic current)",
]
"""They only read, but with no DATABASE_URL they read the developer's `waystack_dev`."""

IMPORTS = [
    "uv run python -c 'from app.main import app'",
    "uv run python -c 'import os, app.db as db; print(db)'",
    "uv run python -Bc 'from app import seed'",
    "uv run python -c'import app.seed'",
    "uv run python -W ignore -c 'from app.config import Settings'",
    "uv run python - <<'EOF'\nfrom scripts import migrate\nmigrate.main()\nEOF",
    "uv run python <<< 'import app.main'",
    "echo 'from app.main import app' | uv run python",
    "cat <<'EOF' | uv run python -\nimport app.main\nEOF",
    "uv run python -c 'def f():\n    from app.db import create_db_engine'",
    "uv run python -c 'import importlib; importlib.import_module(\"app.main\")'",
    "uv run python -c 'from app.main import app; print($X)'",  # not Python until the shell ran
    "uv run python -m app.seed",
]


@pytest.mark.parametrize(
    "command",
    [
        *READS,
        *IMPORTS,
        "uv run scripts/seed_demo.py --yes",
        "./scripts/migrate.py",
        "uv run -m scripts.migrate",
        "uv run python -W ignore scripts/migrate.py",
        "uv run python -mscripts.seed_demo --yes",
        "uv run gunicorn app.main:app",
    ],
)
def test_a_command_that_would_open_the_default_database_is_blocked(command: str) -> None:
    assert run_hook(command).returncode == 2
    assert run_hook(command, env_url="sqlite:///waystack-dev.db").returncode == 2
    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "uv run alembic heads",
        "uv run alembic branches",
        "uv run alembic history",
        "uv run alembic history --verbose -r base:head",
        "uv run alembic show head",
        "uv run alembic current --help",
        "uv run alembic history -h",
        "uv run python -c 'from app.domain.market import SEARCH_GROUPS'",
        "uv run python -c 'import json; print(1)'",
        "uv run python - <<'EOF'\ntext = 'from app.main import app'\nEOF",  # text, not an import
        "uv run python -c 'import application, happy.app'",
        "uv run python scripts/check_leaks.py",
        "echo 'from app.main import app' | uv run python scripts/x.py",
        "make start-database",
        "make db",
    ],
)
def test_a_command_that_opens_no_database_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


def test_the_environment_of_the_session_counts() -> None:
    command = "uv run alembic upgrade head"

    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 0
    assert run_hook(command, env_url="sqlite:///waystack-dev.db").returncode == 2


def test_a_command_inline_wins_over_the_environment() -> None:
    command = "DATABASE_URL=sqlite:///waystack-dev.db uv run alembic upgrade head"

    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 2


def test_other_tools_and_bad_input_pass() -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps({"tool_name": "Read", "tool_input": {}}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert (
        subprocess.run(
            [sys.executable, str(HOOK)],
            input="not json",
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )


@pytest.mark.parametrize(
    "command",
    [
        "caffeinate -i make dev",
        "caffeinate -dims -t 60 uv run alembic upgrade head",
        "timeout 60 uv run fastapi dev app/main.py",
        "timeout -k 5 --signal=KILL 60 make seed",
        "nohup uv run uvicorn app.main:app &",
        "nice make migrate",
        "nice -n 10 uv run alembic upgrade head",
        "time uv run python scripts/seed_demo.py --yes",
        "time -p make dev",
        "echo head | xargs uv run alembic upgrade",
        "xargs -n 1 -I {} make dev < targets.txt",
        "env -i PATH=/bin uv run alembic upgrade head",
        "env -u HOME make dev",
        f"env -i {AGENT.replace('agent', 'dev')} make dev",
        "caffeinate -i timeout 60 nice -n 5 make dev",
    ],
)
def test_a_wrapper_command_does_not_hide_a_database_command(command: str) -> None:
    assert run_hook(command).returncode == 2


def test_env_i_drops_the_session_database_url() -> None:
    command = "env -i uv run alembic upgrade head"

    assert run_hook(command, env_url="sqlite:///waystack-agent.db").returncode == 2
    assert run_hook(f"env -i {AGENT} uv run alembic upgrade head").returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        'bash -lc "make dev"',
        "sh -ec 'uv run alembic upgrade head'",
        "zsh -ic 'uv run fastapi dev app/main.py'",
        "bash -o pipefail -xc 'make seed'",
        "bash -c -e 'make migrate'",
    ],
)
def test_combined_shell_flags_are_read_like_bash_c(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "echo $(make dev)",
        "`uv run alembic upgrade head`",
        'echo "$(uv run python scripts/seed_demo.py --yes)"',
        'echo "done: `make migrate`"',
        "echo $(echo $(make seed))",
        f"{AGENT} echo $(make dev)",
    ],
)
def test_a_command_substitution_is_checked(command: str) -> None:
    assert run_hook(command).returncode == 2


def test_a_command_substitution_sees_an_earlier_export() -> None:
    assert run_hook(f"export {AGENT}; echo $(make dev)").returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        'echo "uv run alembic upgrade head" | bash',
        "echo make dev | sh -s",
        "printf 'make seed\\n' | zsh",
        "echo 'make dev' | caffeinate -i bash -e",
        "/bin/echo make dev | bash",
        "/usr/bin/printf 'make seed' | /bin/sh",
    ],
)
def test_a_command_piped_into_a_shell_is_checked(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        f'echo "{AGENT} uv run alembic upgrade head" | bash',
        "echo 'make -n dev' | bash",
        "echo make dev | grep make",
        "echo make dev || bash scripts/other.sh",
    ],
)
def test_a_harmless_command_piped_into_a_shell_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize("command", ["make -nB dev", "make -Bn migrate", "make -sn seed"])
def test_bundled_dry_run_flags_are_a_dry_run(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize("command", ["make -B dev", "make -Cnested dev", "make -fnot.mk dev"])
def test_an_n_inside_an_option_value_is_no_dry_run(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'Block caffeinate -i make dev and `make dev` and $(make dev)'",
        'git commit -m "Block bash -lc \\"make dev\\" and \\`make seed\\`"',
        "git commit -F - <<'MSG'\nLook through `timeout 60 make dev`\n\n"
        "echo $(make dev) | bash\nMSG",
        "gh pr create --body \"$(cat <<'EOF'\nBlocks `uv run alembic upgrade head`,\n"
        '$(make dev) and echo make dev | bash\nEOF\n)"',
        "caffeinate -i uv run pytest -m 'not wip and not slow'",
        "timeout 600 uv run pytest",
        "nice make -n dev",
        "caffeinate -i make -n dev",
        "bash -lc 'uv run alembic heads'",
        "echo $(uv run alembic heads)",
        "echo 'uv run alembic history' | bash",
        f"caffeinate -i {AGENT} make dev",
        f"timeout 60 env {AGENT} uv run fastapi dev app/main.py",
        "ls # $(make dev)",
        "echo make dev | tee notes.txt",
    ],
)
def test_text_and_read_only_commands_still_pass(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        'bash -c "echo $(date)"; make dev',
        'eval "$(ls)"; make dev',
        'echo "$(date)" | bash; make dev',
        'bash -c "echo `date` $(make dev)"',
    ],
)
def test_a_substitution_inside_a_nested_command_does_not_stop_the_check(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize("command", ['bash -c "echo $(date)"', 'eval "$(ls)"'])
def test_a_harmless_substitution_inside_a_nested_command_passes(command: str) -> None:
    result = run_hook(command)

    assert result.returncode == 0
    assert result.stderr == ""


@pytest.mark.parametrize("step", ["segments", "fold_heredocs"])
def test_a_crash_in_the_guard_blocks_the_command(
    step: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    spec = importlib.util.spec_from_file_location("guard_database", HOOK)
    assert spec is not None and spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "guard_database", guard)
    spec.loader.exec_module(guard)

    def crash(text: str) -> None:
        raise IndexError(text)

    monkeypatch.setattr(guard, step, crash)
    command = {"tool_name": "Bash", "tool_input": {"command": "git status"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(command)))

    with pytest.raises(SystemExit) as exited:
        guard.main()

    assert exited.value.code == 2
    assert "could not parse" in capsys.readouterr().err


@pytest.mark.parametrize(
    "command",
    [
        "ls #note\nmake dev",
        "echo a#b; make dev",
        "echo ${#x}; make dev",
        "echo ${#x} $(make dev)",
        "ls # $(date)\nmake dev",
    ],
)
def test_a_comment_or_a_mid_word_hash_does_not_hide_later_commands(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize("command", ["ls # $(make dev)", "ls # make dev", "echo a#b # make dev"])
def test_a_command_in_a_comment_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "{ make dev; }",
        "if true; then make dev; fi",
        "if false; then ls; else uv run alembic upgrade head; fi",
        "if false; then ls; elif true; then make seed; fi",
        "for i in 1; do make dev; done",
        "while true; do make dev; done",
        "until false; do make migrate; done",
        "! make dev",
        "while make dev; do ls; done",
    ],
)
def test_a_command_after_a_reserved_word_is_checked(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "for f in *.py; do ruff check $f; done",
        "if [ -f x ]; then ls; fi",
        "{ git status; }",
        f"if true; then {AGENT} make dev; fi",
    ],
)
def test_a_harmless_compound_command_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize("payload", ["[]", '"x"', "null", "3"])
def test_json_that_is_not_an_object_blocks(payload: str) -> None:
    result = subprocess.run(
        [sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, check=False
    )

    assert result.returncode == 2
    assert "could not parse" in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        'env -S "make dev"',
        'env --split-string="make dev"',
        "env --split-string 'uv run alembic upgrade head'",
        "env -S'make seed'",
        'env -S "make" dev',
    ],
)
def test_env_split_string_is_read_as_the_command(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command", ['env -S "ls -la"', f'env -S "{AGENT} make dev"', 'env -S "make -n dev"']
)
def test_a_harmless_env_split_string_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "exec make dev",
        "exec -a name uv run alembic upgrade head",
        "command make dev",
        "command -p make seed",
        "sudo make dev",
        "sudo -u www -E make migrate",
        "echo make dev | sudo bash",
        "echo make dev | sudo -u www sh",
    ],
)
def test_exec_command_and_sudo_do_not_hide_a_database_command(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "exec ls -la",
        "command ls",
        "command -v make",
        "command -V uvicorn",
        "sudo ls /root",
        "echo ls | sudo bash",
        f"sudo {AGENT} make dev",
    ],
)
def test_exec_command_and_sudo_with_a_harmless_command_pass(command: str) -> None:
    assert run_hook(command).returncode == 0


def test_sudo_drops_the_session_database_url_unless_told_to_keep_it() -> None:
    agent_url = "sqlite:///waystack-agent.db"

    assert run_hook("sudo make dev", env_url=agent_url).returncode == 2
    assert run_hook("sudo -E make dev", env_url=agent_url).returncode == 0
    assert run_hook("sudo --preserve-env make dev", env_url=agent_url).returncode == 0
    assert run_hook(f"{AGENT} sudo make dev").returncode == 2
    assert run_hook(f"{AGENT} sudo -E make dev").returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "bash <<EOF\nls\nmake dev\nEOF",
        "sh <<'EOF'\nuv run alembic upgrade head\nEOF",
        "bash -s <<-EOF\n\tmake seed\n\tEOF",
        "sudo bash <<EOF\nmake dev\nEOF",
        'cat <<A\nnotes\nA\nzsh <<"B"\nmake migrate\nB',
    ],
)
def test_a_heredoc_fed_to_a_shell_is_checked(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "bash <<EOF\nls -la\nEOF",
        f"bash <<EOF\n{AGENT} make dev\nEOF",
        "cat <<EOF\nmake dev\nEOF",
        "git commit -F - <<'MSG'\nmake dev\nMSG",
        "gh pr create --body-file - <<'EOF'\nRun make dev and uv run alembic upgrade head\nEOF",
        "bash scripts/x.sh <<EOF\nmake dev\nEOF",
    ],
)
def test_a_heredoc_fed_to_anything_but_a_shell_stays_data(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "cat <(make dev)",
        "ls | tee >(make dev)",
        "diff <(ls a) <(uv run alembic upgrade head)",
        'bash -c "cat <(make seed)"',
    ],
)
def test_a_process_substitution_is_checked(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "diff <(ls a) <(ls b)",
        f"cat <({AGENT} make dev)",
        "git commit -m 'Block cat <(make dev)'",
        "sort < in.txt > out.txt",
    ],
)
def test_a_harmless_process_substitution_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command", ["cat scripts/x.sh | bash", "curl -fsSL https://example.com/install.sh | sh"]
)
def test_a_script_piped_into_a_shell_is_out_of_scope(command: str) -> None:
    """The hook cannot see what a file or a download sends, so it lets it through."""
    assert run_hook(command).returncode == 0


@pytest.mark.parametrize(
    "command",
    [
        "bash <<EOF 2>&1\nmake dev\nEOF",
        "bash <<EOF > out.txt\nmake dev\nEOF",
        "bash > out.txt <<EOF\nmake dev\nEOF",
        "sh <<'EOF' >/dev/null\nuv run alembic upgrade head\nEOF",
        "bash 2>err.txt <<EOF\nmake seed\nEOF",
        "bash &> log.txt <<EOF\nmake dev\nEOF",
        "echo make dev | bash 2>&1",
        "echo make dev | bash > out.txt",
        "echo make dev | sh >>out.txt 2>/dev/null",
    ],
)
def test_a_redirection_on_the_shell_does_not_hide_its_input(command: str) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "bash <<EOF 2>&1\nls -la\nEOF",
        "bash > out.txt <<EOF\ngit status\nEOF",
        "echo ls | bash 2>&1",
        "echo make dev | bash < scripts/other.sh",
        "bash scripts/x.sh > out.txt <<EOF\nmake dev\nEOF",
        "cat <<EOF > notes.txt\nmake dev\nEOF",
    ],
)
def test_a_harmless_shell_with_a_redirection_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


# Gaps found in the v0.0.4 security review (#249).
@pytest.mark.parametrize(
    "command",
    [
        "cat <<EOF | bash\nmake dev\nEOF",
        "cat <<'EOF' | sh -s\nuv run alembic upgrade head\nEOF",
        'bash <<< "make dev"',
        "sh <<<'uv run alembic upgrade head'",
        "echo make dev | sudo -s",
        "sudo -s make dev",
        "sudo -i <<EOF\nmake seed\nEOF",
        "echo make dev | bash -s foo",
        "bash -s foo bar <<EOF\nmake migrate\nEOF",
    ],
)
def test_a_command_a_shell_reads_from_a_heredoc_a_here_string_or_sudo_s_is_checked(
    command: str,
) -> None:
    assert run_hook(command).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        "cat <<EOF | bash\nls -la\nEOF",
        f"cat <<EOF | bash\n{AGENT} make dev\nEOF",
        "cat <<EOF | grep make\nmake dev\nEOF",
        'bash <<< "ls"',
        "git commit -m x <<< 'make dev'",
        "echo ls | sudo -s",
        "echo ls | bash -s foo",
    ],
)
def test_a_harmless_command_fed_to_a_shell_the_same_ways_passes(command: str) -> None:
    assert run_hook(command).returncode == 0


def test_sudo_preserve_env_with_a_list_keeps_only_the_listed_variables() -> None:
    agent_url = "sqlite:///waystack-agent.db"

    assert run_hook("sudo --preserve-env=HOME make dev", env_url=agent_url).returncode == 2
    assert (
        run_hook("sudo --preserve-env=HOME,DATABASE_URL make dev", env_url=agent_url).returncode
        == 0
    )


# Postgres (#258): an allowlist. These run the hook in this process, which is much faster.
SERVER = "127.0.0.1:54329"
AGENT_PG = f"DATABASE_URL=postgresql+psycopg://waystack:local@{SERVER}/waystack_agent"
DEV_PG = f"DATABASE_URL=postgresql+psycopg://waystack:local@{SERVER}/waystack_dev"


def load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guard_database", HOOK)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["guard_database"] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


guard = load_guard()


def verdict(command: str, cwd: Path = PROJECT_ROOT, **session: str) -> tuple[int, str]:
    """The hook's exit code and message for `command`, in a session with these variables."""
    stderr = io.StringIO()
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    with (
        pytest.MonkeyPatch.context() as patch,
        contextlib.redirect_stderr(stderr),
        pytest.raises(SystemExit) as exited,
    ):
        patch.setattr("os.environ", session)
        patch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        guard.main()
    assert isinstance(exited.value.code, int)
    assert "could not parse" not in stderr.getvalue(), stderr.getvalue()
    return exited.value.code, stderr.getvalue()


def blocked(command: str, **session: str) -> bool:
    return verdict(command, PROJECT_ROOT, **session)[0] == 2


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql://{SERVER}/waystack_agent",
        f"postgres://waystack@{SERVER}/waystack_scratch",
        f"postgresql+psycopg://waystack:local@{SERVER}/waystack_scratch_258",
        "postgresql://localhost:54329/waystack_test",
        "postgresql://[::1]:54329/waystack_test_gw0",
    ],
)
def test_an_agent_postgres_database_passes(url: str) -> None:
    assert not blocked(f"DATABASE_URL={url} uv run alembic upgrade head")
    assert not blocked(f"export DATABASE_URL='{url}'; make dev")
    assert not blocked("uv run python scripts/seed_demo.py --yes", DATABASE_URL=url)


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql://{SERVER}/waystack_dev",
        f"postgresql://{SERVER}/waystack",
        f"postgresql://{SERVER}/postgres",
        f"postgresql://{SERVER}/waystack_agent_2",
        f"postgresql://{SERVER}/waystack_scratch_",
        f"postgresql://{SERVER}/waystack_scratchy",
        f"postgresql://{SERVER}/Waystack_Agent",
        f"postgresql://{SERVER}/waystack_agent/x",
        f"postgresql://{SERVER}/",
        f"postgresql://{SERVER}",
        "postgresql://",
        # Another host, no host, or more than one.
        "postgresql://db.example.com:54329/waystack_agent",
        "postgresql://127.0.0.1.example.com:54329/waystack_agent",
        "postgresql://10.0.0.5:54329/waystack_agent",
        "postgresql:///waystack_agent",
        "postgresql://:54329/waystack_agent",
        f"postgresql://{SERVER},db.example.com:5432/waystack_agent",
        f"postgresql://{SERVER}@db.example.com/waystack_agent",
        # Another product's server on this machine.
        "postgresql://127.0.0.1:5432/waystack_agent",
        "postgresql://127.0.0.1/waystack_agent",
        # Query parameters can replace the host or the name.
        f"postgresql://{SERVER}/waystack_agent?host=db.example.com",
        f"postgresql://{SERVER}/waystack_agent?dbname=waystack_dev",
        f"postgresql://{SERVER}/waystack_agent?sslmode=disable",
        f"postgresql://{SERVER}/waystack_agent#x",
        # Encoded, or not resolved by the hook.
        f"postgresql://{SERVER}/waystack%5Fdev",
        f"postgresql://{SERVER}/waystack_agent%00",
        f"postgresql://a%40b@{SERVER}/waystack_agent",
        f"postgresql://{SERVER}/$NAME",
        f"postgresql://waystack:$PASS@{SERVER}/waystack_agent",
        "$URL",
        "${URL:-x}",
        "$(cat url.txt)",
        # Any other scheme.
        f"POSTGRESQL://{SERVER}/waystack_dev",
        f"postgresql+asyncpg://{SERVER}/waystack_dev",
        "mysql://127.0.0.1/waystack_agent",
    ],
)
def test_any_other_address_is_blocked(url: str) -> None:
    assert blocked(f'DATABASE_URL="{url}" uv run alembic upgrade head')
    assert blocked("uv run fastapi dev app/main.py", DATABASE_URL=url)


@pytest.mark.parametrize(
    "command",
    [
        "uv run alembic downgrade -1",
        "uv run python scripts/seed_demo.py --yes --configured-database",
        "uv run python -m scripts.migrate",
        "uv run fastapi run app/main.py",
        "uv run uvicorn app.main:app",
        "make migrate",
    ],
)
def test_every_guarded_command_reads_the_postgres_address(command: str) -> None:
    assert blocked(f"{DEV_PG} {command}")
    assert blocked(f"bash -c '{DEV_PG} {command}'")
    assert not blocked(f"{AGENT_PG} {command}")


def test_the_message_names_a_postgres_and_a_sqlite_address() -> None:
    _, message = verdict(f"{DEV_PG} make dev")

    assert "127.0.0.1:54329/waystack_agent" in message
    assert "waystack-agent.db" in message
    assert len(message.strip().splitlines()) == 1


@pytest.mark.parametrize("variable", ["PGHOSTADDR=10.0.0.5", "PGSERVICE=production"])
def test_a_variable_that_redirects_libpq_is_blocked(variable: str) -> None:
    name, value = variable.split("=")

    assert blocked(f"{variable} {AGENT_PG} make dev")
    assert blocked(f"export {variable}; {AGENT_PG} make dev")
    assert blocked(f"{variable}; export {name}; {AGENT_PG} make dev")
    assert blocked(f"{AGENT_PG} make dev", **{name: value})
    assert not blocked(f"{variable} {AGENT} make dev")  # SQLite does not read it


def test_a_make_variable_does_not_replace_the_checked_address() -> None:
    assert blocked(f"{AGENT_PG} make migrate {DEV_PG}")
    assert blocked(f"{AGENT} make migrate {DEV_PG}")
    assert not blocked(f"{AGENT} make migrate {AGENT_PG}")


def test_reassigning_an_exported_address_counts() -> None:
    assert blocked(f"export {AGENT_PG}; {DEV_PG}; make migrate")


def test_unquoted_variables_in_a_sqlite_address_still_pass() -> None:
    assert not blocked("DATABASE_URL=sqlite:///$PWD/waystack-agent.db make dev")


LOCAL = "-h 127.0.0.1 -p 54329"


@pytest.mark.parametrize(
    "command",
    [
        f"psql {LOCAL} -U waystack -d waystack_scratch -c 'select 1'",
        f"psql {LOCAL} waystack_agent waystack",
        "psql --host=localhost --port=54329 --dbname=waystack_test_gw0 -f x.sql",
        "psql -Atqh ::1 -p54329 -dwaystack_scratch",
        f"psql postgresql://waystack:local@{SERVER}/waystack_scratch -c 'select 1'",
        f"psql -d postgresql://{SERVER}/waystack_scratch",
        "PGHOST=127.0.0.1 PGPORT=54329 PGDATABASE=waystack_scratch psql -c 'select 1'",
        "export PGHOST=localhost PGPORT=54329; psql -d waystack_scratch",
        f"PGPASSWORD=local createdb {LOCAL} -U waystack waystack_scratch_258",
        f"createdb {LOCAL} -T template0 --maintenance-db=postgres waystack_test",
        f"dropdb --if-exists {LOCAL} waystack_scratch_258 2>/dev/null",
        f"pg_restore --clean --if-exists {LOCAL} -d waystack_scratch dump.bin",
        "pg_restore -l dump.bin",  # no database: it only reads the file
        f"pg_dump {LOCAL} waystack_agent > dump.sql",
        f"pg_dump {LOCAL} -Fc -f dump.bin -d waystack_agent",
        f"echo 'select 1' | psql {LOCAL} -d waystack_scratch",
        f"psql {LOCAL} -d waystack_scratch -c '\\copy t from x.csv'",
        f"psql {LOCAL} -d waystack_scratch -c 'drop database if exists waystack_scratch_1'",
        "psql --version",
        "dropdb --help",
        "command -v psql",
        "which psql",
        "git commit -m 'Run dropdb waystack_dev and psql -d waystack_dev'",
        "grep -rn psql docs",
    ],
)
def test_a_postgres_client_on_an_agent_database_passes(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        # No database, no host or no port named.
        "psql",
        f"psql {LOCAL}",
        f"createdb {LOCAL}",
        f"dropdb {LOCAL}",
        "psql -d waystack_scratch",
        "psql -h 127.0.0.1 -d waystack_scratch",
        "psql -p 54329 -d waystack_scratch",
        "PGDATABASE=waystack_scratch psql",
        # Another database.
        f"psql {LOCAL} -d waystack_dev",
        f"psql {LOCAL} waystack_dev",
        f"psql {LOCAL} -d waystack_scratch -d waystack_dev",
        f"psql {LOCAL} -Atqd waystack_dev",
        f"psql {LOCAL} --dbn=waystack_dev",
        f"psql {LOCAL} -d postgres",
        f"psql {LOCAL} -d $NAME",
        f"psql {LOCAL} $ARGS",
        f"psql {LOCAL} -d 'host=db.example.com dbname=waystack_scratch'",
        f"PGDATABASE=waystack_dev psql {LOCAL}",
        f"dropdb {LOCAL} waystack_dev",
        f"dropdb --force {LOCAL} waystack_dev",
        f"createdb {LOCAL} -T waystack_dev waystack_scratch",
        f"createdb {LOCAL} --maintenance-db=postgresql://db.example.com/x waystack_scratch",
        f"pg_restore --clean {LOCAL} -d waystack_dev dump.bin",
        f"pg_dump {LOCAL} waystack_dev",
        # Another server.
        "psql -h db.example.com -p 54329 -d waystack_scratch",
        "psql -h 127.0.0.1,db.example.com -p 54329 -d waystack_scratch",
        "psql -h /tmp -p 54329 -d waystack_scratch",
        "psql -h 127.0.0.1 -p 5432 -d waystack_scratch",
        f"psql {LOCAL} -d waystack_scratch -h db.example.com",
        "psql postgresql://db.example.com/waystack_scratch",
        f"psql 'postgresql://{SERVER}/waystack_scratch?host=db.example.com'",
        "PGHOST=db.example.com PGPORT=54329 psql -d waystack_scratch",
        f"PGHOSTADDR=10.0.0.5 psql {LOCAL} -d waystack_scratch",
        f"PGSERVICE=production psql {LOCAL} -d waystack_scratch",
        f"export PGSERVICE=production; psql {LOCAL} -d waystack_scratch",
        # -C recreates the database named in the archive, whatever -d says.
        f"pg_restore -C --clean {LOCAL} -d waystack_scratch dump.bin",
        # Roles and full dumps are about the whole server.
        f"createuser {LOCAL} someone",
        f"dropuser {LOCAL} waystack",
        f"pg_dumpall {LOCAL}",
        # SQL that leaves the database it was given.
        f"psql {LOCAL} -d waystack_scratch -c 'DROP DATABASE waystack_dev'",
        f"psql {LOCAL} -d waystack_scratch -c 'drop database if exists \"waystack_dev\"'",
        f"psql {LOCAL} -d waystack_scratch -c '\\c waystack_dev'",
        f"psql {LOCAL} -d waystack_scratch <<'EOF'\n\\connect waystack_dev\nEOF",
        f"psql {LOCAL} -d waystack_scratch <<< 'alter database waystack_dev rename to x'",
        f"echo 'drop database waystack_dev' | psql {LOCAL} -d waystack_scratch",
        # An option the guard does not know could be anything.
        f"psql {LOCAL} -d waystack_scratch --unknown",
        # Behind what the guard already looks through.
        "/opt/homebrew/bin/dropdb waystack_dev",
        "timeout 5 dropdb waystack_dev",
        "bash -c 'dropdb waystack_dev'",
        "echo $(psql -d waystack_dev -c 'select 1')",
        "echo waystack_dev | xargs dropdb",
        "uv run psql -d waystack_dev",
    ],
)
def test_a_postgres_client_on_anything_else_is_blocked(command: str) -> None:
    code, message = verdict(command)

    assert code == 2
    assert "-d waystack_agent" in message
    assert len(message.strip().splitlines()) == 1


def test_the_postgres_variables_of_the_session_count() -> None:
    session = {"PGHOST": "127.0.0.1", "PGPORT": "54329", "PGDATABASE": "waystack_scratch"}

    assert not blocked("psql -c 'select 1'", **session)
    assert blocked("sudo psql -c 'select 1'", **session)  # sudo drops them
    assert blocked("psql", **(session | {"PGDATABASE": "waystack_dev"}))
    assert blocked("psql", **(session | {"PGSERVICE": "production"}))
    assert blocked("PGDATABASE=waystack_dev; psql", **session)


@pytest.mark.parametrize(
    "command",
    [
        "docker exec waystack-postgres-1 psql -U waystack -d waystack_scratch",
        "docker exec -it -u postgres waystack-postgres-1 createdb waystack_scratch_258",
        "docker container exec waystack-postgres-1 dropdb waystack_scratch_258",
        "docker compose exec -T postgres psql -U waystack waystack_agent -c 'select 1'",
        "docker compose -f compose.yaml --profile test exec db psql -d waystack_test",
        "docker-compose exec db psql -h localhost -p 5432 -d waystack_test",
        "docker compose exec db psql postgresql://waystack@localhost:5432/waystack_test",
        "docker compose exec -e PGDATABASE=waystack_scratch db psql -c 'select 1'",
        "docker compose exec db bash -c 'psql -d waystack_scratch'",
        "docker compose exec -T db psql -d waystack_scratch <<'EOF'\nselect 1;\nEOF",
        # No Postgres client: as before.
        "docker compose up --build",
        "docker compose --profile test down",
        "docker compose down --remove-orphans -t 5",
        "docker compose exec app ls /data",
        "docker compose --profile test run --rm app-test python scripts/seed_demo.py --yes",
        "docker exec other-web-1 ls",
        "docker ps -a",
        "docker logs -f waystack-postgres-1",
        "docker",
        "docker volume ls",
        "docker volume rm other_cache",
        "docker volume prune -f",
        "docker system prune -f",
        "git commit -m 'Block docker compose down -v'",
    ],
)
def test_docker_on_an_agent_database_or_without_a_client_passes(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "docker exec waystack-postgres-1 psql",
        "docker exec waystack-postgres-1 psql -d waystack_dev",
        "docker exec waystack-postgres-1 dropdb waystack_dev",
        "docker exec waystack-postgres-1 dropuser waystack",
        "docker exec waystack-postgres-1 psql -h db.example.com -d waystack_scratch",
        "docker exec waystack-postgres-1 psql -h localhost -p 6000 -d waystack_scratch",
        "docker exec -e PGHOST=db.example.com waystack-postgres-1 psql -d waystack_scratch",
        "docker exec --env=PGSERVICE=x waystack-postgres-1 psql -d waystack_scratch",
        "docker exec --env-file x.txt waystack-postgres-1 psql -d waystack_scratch",
        "docker exec waystack-postgres-1 env PGHOST=db.example.com psql -d waystack_scratch",
        "docker compose exec db psql -d waystack_dev",
        "docker compose exec db bash -c 'dropdb waystack_dev'",
        "docker compose exec -T db bash <<'EOF'\ndropdb waystack_dev\nEOF",
        "docker compose exec -T db psql -d waystack_test <<'EOF'\ndrop database waystack_dev\nEOF",
        "echo 'dropdb waystack_dev' | docker compose exec -T db sh",
        # Another product's container, or one the hook cannot tell.
        "docker exec other-postgres-1 psql -d waystack_scratch",
        "docker exec other-postgres-1 sh -c 'psql -d waystack_scratch'",
        "docker exec my-waystack-1 psql -d waystack_scratch",
        "docker exec $CONTAINER psql -d waystack_scratch",
        "docker exec $(docker ps -q) psql -d waystack_scratch",
        "docker -H ssh://example.com exec waystack-postgres-1 psql -d waystack_scratch",
        "docker --context prod exec waystack-postgres-1 psql -d waystack_scratch",
        "docker compose -p other exec db psql -d waystack_scratch",
        "docker compose -f /srv/other/compose.yaml exec db psql -d waystack_scratch",
        "docker compose --project-directory /srv/other exec db psql -d waystack_scratch",
        "COMPOSE_PROJECT_NAME=other docker compose exec db psql -d waystack_scratch",
        "export COMPOSE_FILE=../other/compose.yaml; docker compose exec db psql waystack_test",
        # A new container is a client on some other server.
        "docker run --rm postgres:17 psql -h host.docker.internal -d waystack_scratch",
        "docker compose run --rm db dropdb -h db waystack_dev",
        "docker run --rm postgres:17 bash -c 'pg_dump -h 10.0.0.5 x'",
        # Options the guard cannot read.
        "docker exec --unknown waystack-postgres-1 psql -d waystack_scratch",
    ],
)
def test_a_postgres_client_in_another_container_or_database_is_blocked(command: str) -> None:
    assert blocked(command)


def test_the_session_variables_do_not_enter_a_container() -> None:
    session = {"PGDATABASE": "waystack_scratch", "PGHOST": "db.example.com"}

    assert blocked("docker compose exec db psql", **session)
    assert not blocked("docker compose exec -e PGDATABASE db psql", **session)
    assert blocked("docker compose exec -e PGDATABASE -e PGHOST db psql", **session)


@pytest.mark.parametrize(
    "command",
    [
        "docker compose down -v",
        "docker compose down --volumes",
        "docker compose down --volumes=true",
        "docker compose down --vol",
        "docker compose down db -v",
        "docker compose down -vt 5 2>&1",
        "docker compose --profile test -p waystack down -v",
        "docker-compose down -v",
        "docker volume rm waystack_waystack-postgres",
        "docker volume remove -f x waystack-postgres",
        "docker volume rm $(docker volume ls -q)",
        "docker volume rm $VOLUME",
        "docker volume ls -q | xargs docker volume rm",
        "docker volume prune -a",
        "docker volume prune -fa",
        "docker volume prune --all --force",
        "docker volume prune --filter all=1",
        "docker system prune --volumes -f",
        "docker system prune -af --volumes",
        "timeout 60 docker compose down -v",
        "bash -c 'docker compose down -v'",
    ],
)
def test_deleting_the_postgres_volume_is_blocked(command: str) -> None:
    code, message = verdict(command)

    assert code == 2
    assert "volume" in message
    assert "DATABASE_URL" not in message  # no address makes this safe
    assert len(message.strip().splitlines()) == 1


# Findings of the independent review of #258.
@pytest.mark.parametrize(
    "command",
    [
        "docker compose down \\\n -v",
        "docker compose \\\n down -v",
        "docker volume prune \\\n --all",
        "docker system prune -af \\\n --volumes",
        f"psql {LOCAL} -d waystack_scratch \\\n -c 'drop database waystack_dev'",
        f"pg_restore {LOCAL} -d waystack_scratch \\\n --create dump.bin",
        "uv run alembic \\\n upgrade head",
        'echo "$(make \\\n dev)"',
        "echo a\\\n#b; make dev",  # the shell joins `a#b`: no comment starts here
        "ls # don't \\\nmake dev",  # a comment is not continued
        "echo 'it \\\nis'; make dev",
        "cat <<EOF \\\n | bash\nmake dev\nEOF",
        f"psql {LOCAL} -d waystack_scratch <<EOF\ndrop data\\\nbase waystack_dev\nEOF",
    ],
)
def test_a_continued_line_is_one_command(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "psql \\\n -h 127.0.0.1 -p 54329 \\\n -d waystack_scratch \\\n -c 'select 1'",
        f"{AGENT_PG} \\\n uv run alembic upgrade head",
        f"{AGENT} \\\n uv run alembic upgrade head",
        "docker compose exec -T db \\\n psql -U waystack -d waystack_scratch",
        "docker compose down \\\n --remove-orphans",
        "git commit -m 'Block this \\\nmake dev'",
        "cat <<'EOF'\ntext \\\nmake dev\nEOF",
    ],
)
def test_a_harmless_continued_line_passes(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "docker exec other-postgres-1 su postgres -c 'psql -c \"select 1\"'",
        "docker exec other-postgres-1 su - postgres -c 'dropdb x'",
        "docker exec other-postgres-1 gosu postgres psql -d app",
        "docker compose exec db su postgres -c 'dropdb waystack_dev'",
        "docker exec waystack-postgres-1 gosu postgres dropdb waystack_dev",
        "docker compose exec db sh -c 'su postgres -c /usr/bin/dropdb'",
        "docker exec -i other-postgres-1 su postgres <<'EOF'\npsql\nEOF",
        "echo 'dropdb x' | docker exec -i other-postgres-1 su postgres",
        "su postgres -c 'dropdb waystack_dev'",
    ],
)
def test_a_client_behind_an_unknown_command_in_a_container_is_blocked(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "docker exec waystack-app-1 env",
        "docker compose exec app env | sort",
        "docker compose exec db command -v psql",
        "docker run --name psql-test alpine ls",
        f"psql {LOCAL} -l",
        "docker compose exec db psql -l",
        f"pg_dump {LOCAL} --no-tablespaces --rows-per-insert=50 waystack_agent",
        f"pgbench {LOCAL} -i -s 5 waystack_scratch",
        f"vacuumdb {LOCAL} --analyze -d waystack_agent",
        f"reindexdb {LOCAL} waystack_agent",
        f"clusterdb {LOCAL} -d waystack_agent",
        f"watch -n 5 psql {LOCAL} -d waystack_agent -l",
        "watch ls",
    ],
)
def test_harmless_container_and_client_commands_pass(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "psql -l",  # the default server is another product's, if any
        f"pgbench {LOCAL} -i waystack_dev",
        f"vacuumdb {LOCAL} --all",
        f"vacuumdb {LOCAL} -d waystack_dev",
        f"reindexdb {LOCAL} waystack_dev",
        f"clusterdb {LOCAL} -a",
        "watch -n 5 psql -d waystack_dev",
        "watch 'make dev'",
        "stdbuf -oL make dev",
    ],
)
def test_more_clients_and_wrappers_are_checked(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    ("sql", "refused"),
    [
        ("create database waystack_scratch_1 template waystack_dev", True),
        ("create database waystack_scratch_1 with template = waystack_dev", True),
        ("create database waystack_scratch_1 with owner x template=waystack_dev", True),
        ("alter database waystack_scratch_1 rename to waystack_dev", True),
        ("select 1; DROP /* x */ DATABASE waystack_dev", True),
        ("select '--'; drop database waystack_dev", True),
        ("create database waystack_scratch_1 template template0", False),
        ("create database waystack_scratch_1 template waystack_agent", False),
        ("alter database waystack_scratch_1 rename to waystack_scratch_2", False),
    ],
)
def test_every_database_name_in_a_statement_counts(sql: str, refused: bool) -> None:
    assert blocked(f'psql {LOCAL} -d waystack_scratch -c "{sql}"') is refused


def test_docker_host_and_context_variables_count_like_their_options() -> None:
    command = "docker compose exec db psql -d waystack_scratch"

    assert blocked(f"DOCKER_HOST=ssh://example.com {command}")
    assert blocked(f"export DOCKER_CONTEXT=prod; {command}")
    assert blocked(command, DOCKER_HOST="ssh://example.com")


def test_compose_reaches_only_the_project_of_this_repository(tmp_path: Path) -> None:
    client = "exec db psql -d waystack_scratch"

    assert blocked(f"cd {tmp_path} && docker compose {client}")
    assert blocked(f"cd {tmp_path}; cd app; docker compose {client}")
    assert blocked(f"pushd {tmp_path}; docker compose {client}")
    assert blocked(f"cd $OTHER && docker compose {client}")
    assert blocked(f"cd && docker compose {client}")
    assert blocked(f"bash -c 'cd {tmp_path}; docker compose {client}'")
    assert blocked(f"docker compose -f {tmp_path}/compose.yaml {client}")
    assert blocked(f"docker compose -f - {client}")
    assert blocked(f"docker compose --project-directory {tmp_path} {client}")
    assert not blocked(f"cd {PROJECT_ROOT} && docker compose {client}")
    assert not blocked(f"cd app && docker compose -f ../compose.yaml {client}")
    assert not blocked(f"docker compose --project-directory . {client}")
    assert not blocked(f"cd {tmp_path} && docker compose up")


def test_a_worktree_of_this_repository_counts_as_the_repository(tmp_path: Path) -> None:
    marker = PROJECT_ROOT / ".git"
    common = marker if marker.is_dir() else Path(marker.read_text().split()[1]).parent.parent
    (tmp_path / ".git").write_text(f"gitdir: {common}/worktrees/example\n")

    assert not blocked(f"cd {tmp_path} && docker compose exec db psql -d waystack_scratch")


def test_the_directory_of_the_session_counts(tmp_path: Path) -> None:
    command = "docker compose exec db psql -d waystack_scratch"

    assert verdict(command, cwd=tmp_path)[0] == 2
    assert verdict(command, cwd=PROJECT_ROOT / "app")[0] == 0


TEST_PG = f"TEST_DATABASE_URL=postgresql+psycopg://waystack:local@{SERVER}"


@pytest.mark.parametrize("tests", ["uv run pytest -q", "python -m pytest", "make test"])
def test_the_tests_run_only_on_a_test_database(tests: str) -> None:
    assert not blocked(tests)
    assert not blocked(f"{AGENT} {tests}")
    assert not blocked(f"{AGENT_PG} {tests}")
    assert not blocked(f"{TEST_PG}/waystack_test {tests}")
    assert not blocked(f"export {TEST_PG}/waystack_test_gw0; {tests}")
    assert blocked(f"{DEV_PG} {tests}")
    assert blocked(f"DATABASE_URL=postgresql://db.example.com/waystack_test {tests}")
    assert blocked(f"{TEST_PG}/waystack_dev {tests}")
    assert blocked(f"{TEST_PG}/waystack_agent {tests}")
    assert blocked(f"{TEST_PG}/waystack_scratch {tests}")
    assert blocked(f"TEST_DATABASE_URL=$URL {tests}")
    assert blocked(tests, TEST_DATABASE_URL=f"postgresql://{SERVER}/waystack_dev")


def test_a_make_variable_for_the_tests_is_checked() -> None:
    assert blocked(f"make test {TEST_PG}/waystack_dev")
    assert not blocked(f"make test {TEST_PG}/waystack_test")


# Second review of #258: a client mentioned by an unknown command is blocked everywhere.
D = f"{LOCAL} waystack_dev"
S = f"psql {LOCAL} -d waystack_scratch"
DROP = "drop database waystack_dev;"


@pytest.mark.parametrize(
    "command",
    [
        f"< dump.sql psql {D}",
        f"2>/dev/null psql {D}",
        f">out.sql pg_dump {D}",
        ">log docker compose down -v",
        "2>&1 docker volume prune -a",
        "docker compose 2>/dev/null down -v",
        ">log make dev",
        "uv run alembic -c '' upgrade head",
        "timeout 5 >log make dev",
        "true;>log make dev",
        "true\n>log make dev",
        "true &&>log make dev",
        "bash 2>log -c 'make dev'",
    ],
)
def test_a_redirection_anywhere_does_not_hide_a_command(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "podman exec other-pg-1 psql",
        "kubectl exec pg -- psql",
        "ssh example.com psql -l",
        f"$(which psql) {D}",
        f"PSQL=psql; $PSQL {D}",
        f"find . -exec psql {D} -f {{}} \\;",
        f"parallel psql {D}",
        f"arch -arm64 psql {D}",
        f"mise exec -- psql {D}",
        f"uv -q run psql {D}",
        f"setsid psql {D}",
        f"flock /tmp/l psql {D}",
        f"script -q /dev/null psql {D}",
        f"noglob psql {D}",
        f"builtin command psql {D}",
        f"doas psql {D}",
        f"ksh -c 'psql {D}'",
        f"fish -c 'psql {D}'",
        f"function f {{ dropdb {D}; }}; f",
        f"f() {{ dropdb {D}; }}; f",
        "python3 -c \"import os; os.system('dropdb x')\"",
        "sudo -iu postgres psql",
        "sudo -Hu postgres dropdb x",
        f"sudo -nu postgres psql {D}",
        "sudo -nu www make dev",
        "echo make dev | sudo -iu www",
        f"{{ echo ls; echo 'psql {D}'; }} | bash",
        "echo make dev |\nbash",
        # A command that prints, used to run something.
        f"sed 's/x/psql {D}/e' f",
        f"sed '1e psql {D}' f",
        f"awk 'BEGIN {{ system(\"psql {D}\") }}'",
        f"git bisect run psql {D}",
        f"git -c alias.x='!psql {D}' x",
        f"grep x $(psql {D})",
        f"cat <<EOF\n$(psql {D})\nEOF",
    ],
)
def test_a_client_behind_an_unknown_command_is_blocked(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        f"echo '-- reset\n{DROP}' | {S}",
        f"{{ echo 'drop database waystack_dev'; }} | {S}",
        f"( echo 'drop database waystack_dev' ) | {S}",
        f"(echo 'drop database waystack_dev')|{S}",
        f"{{ echo 'drop database'; echo 'waystack_dev'; }} | {S}",
        f"echo '{DROP}' | tee x.sql | {S}",
        f"echo '{DROP}' | cat | {S}",
        f"echo '{DROP}' | sed 's/a/b/' | {S}",
        f"cat - <<'EOF' | {S}\n{DROP}\nEOF",
        f"if true; then echo '{DROP}'; fi | {S}",
        f"echo '{DROP}' | {{ {S}; }}",
        f"{{ {S}; }} <<< '{DROP}'",
        f"echo '{DROP}' | bash -c '{S}'",
        f"echo '{DROP}' | docker compose exec -T db psql -d waystack_scratch",
        f"{S} -c '\\! dropdb waystack_dev'",
        f"{S} -c '\\!ls'",
    ],
)
def test_all_the_sql_of_a_pipeline_is_checked(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        f"{DEV_PG} uv run alembic current",
        f"{DEV_PG} uv run alembic check",
        f"{TEST_PG}/waystack_dev uv run coverage run -m pytest",
        "docker run -v waystack_waystack-postgres:/data alpine ls",
        "docker run --rm --volume=waystack-postgres:/data alpine rm -rf /data",
        "docker run --mount type=volume,source=waystack-postgres,target=/data alpine ls",
        "docker container run --volumes-from waystack-postgres-1 alpine ls",
        "docker compose exec db rm -rf /var/lib/postgresql/data",
        "docker compose exec db sh -c 'cd /var/lib/postgresql && rm -rf data'",
        "docker compose exec -w /var/lib/postgresql db rm -rf data",
        "docker exec waystack-postgres-1 find /var/lib/postgresql -delete",
    ],
)
def test_other_ways_to_the_developers_data_are_blocked(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "docker compose down --wait",
        "docker compose exec --no-TTY db psql -d waystack_scratch",
        "docker compose exec db which psql",
        "docker compose exec db ls /var/lib/postgresql",
        "docker run --rm -v $PWD:/app alpine ls",
        "docker run --rm -v /srv/waystack:/app alpine ls",
        "(cd /tmp && ls); docker compose exec db psql -d waystack_scratch",
        f"{AGENT_PG} uv run alembic current",
        f"2>/dev/null {S} -c 'select 1' >out.txt",
        f"{S} -At -c 'select 1' | wc -l",
        f"git commit -m 'Block {DROP} through psql'; echo 'select 1' | {S}",
        f"echo 'drop database waystack_scratch_1' | {S}",
        f"test \"$({S} -c 'select 1')\" = 1",
        f'n=$({S} -c "select 1")',
        "grep -rn 'psql\\|dropdb' docs | head -5",
        "rg psql | sort | uniq -c",
        "sed -n '/psql/p' README.md",
        "sed 's/psql/pg/g' README.md",
        "sed -i '' 's/a/psql/' notes.md",  # an empty argument does not end the command
        "awk '/psql/ {print $1}' README.md",
        "find . -name psql",
        "brew info psql",
        "type psql",
        "uv run pytest -k psql",
        "uv run python -m pytest -k psql",
        "npx ctx7@latest docs /postgres/postgres 'psql options'",
        "cat > notes.md <<'EOF'\nRun psql and dropdb waystack_dev\nEOF",
        "gh pr create --body \"$(cat <<'EOF'\nBlocks `sudo -iu postgres psql`,\n"
        '{ dropdb x; } and find -exec psql\nEOF\n)"',
        "git commit -F - <<'MSG'\nBlock $PSQL and docker compose down -v\n\ndropdb x\nMSG",
        "$EDITOR notes.md",
    ],
)
def test_commands_that_only_read_print_or_install_pass(command: str) -> None:
    assert not blocked(command)


# Final review of #258: a forbidden address counts whatever program gets it.
DEV_ADDRESS = f"postgresql+psycopg://waystack:local@{SERVER}/waystack_dev"
REMOTE_ADDRESS = "postgresql://db.example.com/prod"
AGENT_ADDRESS = f"postgresql+psycopg://waystack:local@{SERVER}/waystack_agent"
CONNECT_CODE = "import psycopg; psycopg.connect('{}')"


@pytest.mark.parametrize(
    "program",
    [
        "uv run python scripts/x.py",
        "uv run python -c 'print(1)'",
        "uv run python - <<'EOF'\nprint(1)\nEOF",
        "./run.sh",
    ],
)
def test_an_assigned_address_is_checked_for_every_program(program: str) -> None:
    for address in (DEV_ADDRESS, REMOTE_ADDRESS):
        assert blocked(f"DATABASE_URL={address} {program}")
        assert blocked(f"TEST_DATABASE_URL={address} {program}")
        assert blocked(f"export DATABASE_URL={address}; {program}")
        assert blocked(f"env DATABASE_URL={address} {program}")
        assert blocked(f"OTHER_URL={address} {program}")
    assert not blocked(f"DATABASE_URL={AGENT_ADDRESS} {program}")
    assert not blocked(f"export DATABASE_URL={AGENT_ADDRESS}; {program}")
    assert not blocked(f"DATABASE_URL=sqlite:///x.db {program}")
    assert blocked(f"TEST_DATABASE_URL={AGENT_ADDRESS} {program}")
    assert not blocked(f"{TEST_PG}/waystack_test {program}")


def test_an_address_in_the_words_of_a_program_is_checked() -> None:
    for address in (DEV_ADDRESS, REMOTE_ADDRESS, "postgres://127.0.0.1/x", "POSTGRES://h/x"):
        code = CONNECT_CODE.format(address)
        assert blocked(f'uv run python -c "{code}"')
        assert blocked(f"uv run python - <<'EOF'\n{code}\nEOF")
        assert blocked(f"python x.py --url={address}")
        assert blocked(f"docker run -e DATABASE_URL={address} app")
        assert blocked(f"docker compose exec -e DATABASE_URL={address} app python x.py")
    code = CONNECT_CODE.format(AGENT_ADDRESS)
    assert not blocked(f'uv run python -c "{code}"')
    assert not blocked(f"uv run python - <<'EOF'\n{code}\nEOF")
    inside = "postgresql://waystack@localhost:5432/waystack_agent"
    assert not blocked(f"docker compose exec -e DATABASE_URL={inside} app python x.py")


@pytest.mark.parametrize(
    "command",
    [
        f"git commit -m 'Block {DEV_ADDRESS}'",
        f"git commit -F - <<'MSG'\nBlock it\n\n{DEV_ADDRESS}\nMSG",
        f"gh pr create --body \"$(cat <<'EOF'\nIt's {REMOTE_ADDRESS}\nEOF\n)\"",
        f"grep -rn '{REMOTE_ADDRESS}' docs",
        "rg 'postgresql://' app",
        f"cat > notes.md <<'EOF'\nDon't use {DEV_ADDRESS}\nEOF",
    ],
)
def test_an_address_that_is_only_text_passes(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "docker compose exec db bash -c 'rm -rf $PGDATA/*'",
        "docker compose exec db sh -c 'rm -rf \"${PGDATA}\"'",
    ],
)
def test_pgdata_is_the_data_folder(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        f"grep -n '<<EOF' x\npsql {LOCAL} -d waystack_dev",
        f"grep -n '<<EOF' x\npsql {LOCAL} -d waystack_dev\ncat <<EOF\ntext\nEOF",
        "grep -n \"<<'SQL'\" x | head\ndocker compose down -v",
        "grep -n \"<<'SQL'\" x | head\ndocker compose down -v\nSQL",
        "echo it\\'s '<<EOF'\nmake dev\nEOF",
        "ls # <<EOF\nmake dev\nEOF",
        "echo 'two\nlines <<EOF'\nmake dev\nEOF",
        "echo \"$(ls '<<EOF')\"\nmake dev\nEOF",
    ],
)
def test_a_quoted_heredoc_mark_does_not_hide_the_next_lines(command: str) -> None:
    assert blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "cat > a.md <<'EOF'\ndon't\nEOF\ncat > b.md <<'EOF'\nmake dev\nEOF",
        'git commit -m "$(cat <<\'EOF\'\nIt\'s "fine"\n\nmake dev\nEOF\n)" && git status',
        "echo 'it' \"it's\" && cat <<EOF\nmake dev\nEOF",
        "ls # don't\ncat <<EOF\nmake dev\nEOF",
    ],
)
def test_a_real_heredoc_after_quotes_stays_data(command: str) -> None:
    assert not blocked(command)


def test_pgcli_is_a_client() -> None:
    assert blocked("pgcli waystack_dev")
    assert blocked(f"pgcli {LOCAL} -d waystack_dev")
    assert blocked("pgcli --dsn production")
    assert not blocked(f"pgcli {LOCAL} -d waystack_agent")


READS_NAMES_ONLY = {"start_database": "looks at the address, and only starts the local server"}
OPENS = {"app.seed", "app.main", "alembic", "sqlalchemy", "sqlmodel"}


def test_every_script_that_opens_the_database_is_guarded() -> None:
    """A new one belongs in `DATABASE_SCRIPTS` of the hook."""
    opening = set[str]()
    for folder in ("scripts", "evals"):
        for path in (PROJECT_ROOT / folder).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported = {
                name
                for node in ast.walk(tree)
                for name in (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [alias.name for alias in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
            }
            if imported & {"app.db", *OPENS} or any(
                name.startswith(("sqlalchemy.", "alembic.")) for name in imported
            ):
                opening.add(path.stem)
    assert {"seed_demo", "migrate", "ai_spending", "deletion_records"} <= opening
    unguarded = {
        name for name in opening if run_hook(f"uv run python scripts/{name}.py").returncode != 2
    }
    assert unguarded == READS_NAMES_ONLY.keys()


# #255: the developer's Docker data and SQLite file.
SEED_IN_DOCKER = "python scripts/seed_demo.py --yes --configured-database"


@pytest.mark.parametrize(
    "command",
    [
        "make seed-docker",
        "make -B seed-docker",
        f"{AGENT} make seed-docker",
        "bash -c 'make seed-docker'",
        f"docker compose run --rm app {SEED_IN_DOCKER}",
        f"docker-compose run app {SEED_IN_DOCKER}",
        f"docker compose exec app {SEED_IN_DOCKER}",
        f"docker compose exec -T app sh -c '{SEED_IN_DOCKER}'",
        f"docker exec waystack-app-1 {SEED_IN_DOCKER}",
        "docker compose run --rm app python -m scripts.seed_demo --yes",
        f"docker compose run --unknown app {SEED_IN_DOCKER}",
    ],
)
def test_resetting_the_developers_docker_data_is_blocked(command: str) -> None:
    code, message = verdict(command)

    assert code == 2
    assert "seed-docker-test" in message


@pytest.mark.parametrize(
    "command",
    [
        "make seed-docker-test",
        "make -n seed-docker",
        f"docker compose --profile test run --rm app-test {SEED_IN_DOCKER}",
        f"docker exec waystack-app-test-1 {SEED_IN_DOCKER}",
        f"docker run --rm -v review:/data waystack-review {SEED_IN_DOCKER}",
        "docker compose run --rm app python --version",
        "git commit -m 'Block make seed-docker'",
    ],
)
def test_the_docker_test_data_can_be_reset(command: str) -> None:
    assert not blocked(command)


@pytest.mark.parametrize(
    "command",
    [
        "rm waystack-dev.db",
        "rm -f ./waystack-dev.db waystack-dev.db-wal",
        "rm waystack-dev.db-wal",
        "rm -f *.db",
        "rm -f waystack*",
        "rm *",
        "rm waystack-{dev,agent}.db",
        'rm "$ROOT/waystack-dev.db"',
        "cd app && rm ../waystack-dev.db",
        "cd $ROOT && rm *.db",
        "sudo rm waystack-dev.db",
        "ls waystack-dev.db && rm waystack-dev.db",
        "bash -c 'rm waystack-dev.db'",
        "ls *.db | xargs rm",
        "echo waystack-dev.db | xargs rm -f",
        "find . -name 'waystack-dev.db' -delete",
        "find . -name '*.db' -delete",
        "find . -name '*.db' -exec rm {} +",
        "unlink waystack-dev.db",
        "mv waystack-dev.db old.db",
        "mv waystack-agent.db waystack-dev.db",
        "cp waystack-agent.db waystack-dev.db",
        "cp -t . /srv/backup/waystack-dev.db",
        "cp /srv/backup/waystack-dev.db .",
        "ln -s waystack-dev.db waystack-agent.db",
        "touch waystack-dev.db",
        "truncate -s 0 waystack-dev.db",
        "gzip waystack-dev.db",
        "dd if=x of=waystack-dev.db",
        "echo x | tee waystack-dev.db",
        "curl -o waystack-dev.db https://example.com/x",
        "sed -i '' 's/a/b/' waystack-dev.db",
        "> waystack-dev.db",
        ": > waystack-dev.db",
        "cat waystack-agent.db >waystack-dev.db",
        "echo x >> ./waystack-dev.db",
        "sqlite3 waystack-dev.db 'delete from developer'",
        "sqlite3 waystack-dev.db \"UPDATE developer SET email = 'x'\"",
        "sqlite3 waystack-dev.db 'select 1; drop table developer'",
        "sqlite3 waystack-dev.db 'pragma user_version = 3'",
        "sqlite3 waystack-dev.db '.restore x.db'",
        "sqlite3 waystack-dev.db 'pragma user_version(3)'",
        "sqlite3 waystack-dev.db 'PRAGMA main.journal_mode (delete)'",
        'sqlite3 waystack-dev.db "$(cat changes.sql)"',
        'sqlite3 waystack-dev.db "`cat changes.sql`"',
        'sqlite3 waystack-dev.db "$SQL"',
        "sqlite3 waystack-dev.db -cmd \"${SQL}\" 'select 1'",
        'echo "$SQL" | sqlite3 waystack-dev.db',
        "sqlite3 $OPTIONS waystack-dev.db 'delete from developer'",
        "sqlite3 waystack-dev.db < changes.sql",
        "sqlite3 waystack-dev.db <<'E'\ninsert into developer values (1);\nE",
        "echo 'vacuum' | sqlite3 waystack-dev.db",
        "cat changes.sql | sqlite3 waystack-dev.db",
        "sqlite3 waystack-agent.db \"attach 'waystack-dev.db' as d; delete from d.developer\"",
        "sqlite3 waystack-agent.db '.save waystack-dev.db'",
        "python3 -c \"import os; os.remove('waystack-dev.db')\"",
        "python3 <<'E'\nfrom pathlib import Path\np = Path('waystack-dev.db')\np.unlink()\nE",
        "python3 -c \"import os; os.system('rm waystack-dev.db')\"",
        "python3 -c \"import sqlite3; sqlite3.connect('waystack-dev.db').execute('drop table x')\"",
        "python3 -c \"import subprocess as s; s.run(['sqlite3', 'waystack-dev.db', 'vacuum'])\"",
        "some-tool waystack-dev.db",
        "git clean -fdx",
        "git clean -xfd",
        "git clean -fX",
        "git -C . clean -f -d -x",
        "git clean -fdx -e waystack-dev.db",
        "bash -c 'git clean -fdx'",
        "git stash --all",
        "git stash push -a -m x",
    ],
)
def test_changing_the_developers_sqlite_file_is_blocked(command: str) -> None:
    code, message = verdict(command)

    assert code == 2
    assert "guard_database" in message
    assert len(message.strip().splitlines()) == 1


@pytest.mark.parametrize(
    "command",
    [
        "ls -l waystack-dev.db",
        "test -f waystack-dev.db && echo there",
        "stat waystack-dev.db",
        "shasum waystack-dev.db",
        "du -h *.db",
        "file waystack-dev.db > kind.txt",
        "find . -name 'waystack-dev.db'",
        "find . -name '*.db' -exec ls -l {} +",
        "cp waystack-dev.db waystack-agent.db",
        "cp waystack-dev.db /srv/backup/",
        "sqlite3 waystack-dev.db 'select count(*) from developer'",
        "sqlite3 waystack-dev.db \"select updated_at from x where y = 'delete'\"",
        "sqlite3 waystack-dev.db .schema",
        "sqlite3 waystack-dev.db 'pragma table_info(developer)'",
        "sqlite3 waystack-dev.db 'pragma main.index_list(developer); pragma user_version'",
        "sqlite3 waystack-dev.db \"select json_extract(data, '$.skills') from x\"",
        'sqlite3 -readonly waystack-dev.db "$SQL"',
        "sqlite3 -readonly waystack-dev.db < queries.sql",
        "sqlite3 'file:waystack-dev.db?mode=ro' 'select 1'",
        "sqlite3 waystack-dev.db 'select 1' | grep -v delete",
        "sqlite3 waystack-dev.db <<'E'\nselect 1;\nE",
        "python3 -c \"import sqlite3; sqlite3.connect('waystack-dev.db').execute('select 1')\"",
        "python3 <<'E'\nt = open('README.md').read()\n"
        "open('README.md', 'w').write(t + 'waystack-dev.db is yours')\nE",
        "python3 <<'E'\np = 'tests/conftest.py'\ns = open(p).read()\n"
        "s = s.replace('NAME = 1', 'NAME = \"waystack-dev.db\"')\nopen(p, 'w').write(s)\nE",
        # An agent's own databases, and other files.
        "rm -f /srv/scratch/waystack.db",
        "rm -f waystack-agent.db waystack-agent-255.db",
        "rm waystack-agent*.db",
        "mv waystack-agent.db waystack-agent-old.db",
        "sqlite3 waystack-agent.db 'delete from developer'",
        "sqlite3 waystack-agent.db '.restore waystack-dev.db'",
        "echo x > waystack-agent.db",
        "rm -rf /srv/scratch/*.db",
        "rm -rf dist/*",
        "find /srv/scratch -name '*.db' -delete",
        "find . -name '*.pyc' -delete",
        "git clean -fd",
        "git clean -ndx",
        "git clean -fd -e x",
        "git stash push -u -m x",
        "git commit -m 'Never rm waystack-dev.db or git clean -fdx'",
        "cat > notes.md <<'E'\nrm waystack-dev.db\nE",
        "grep -rn 'rm waystack-dev.db' docs",
        "uv run pytest -k waystack-dev.db",
    ],
)
def test_reading_that_file_and_changing_others_passes(command: str) -> None:
    code, message = verdict(command)

    assert code == 0, message


def test_a_glob_outside_a_checkout_cannot_hold_the_developers_file(tmp_path: Path) -> None:
    assert verdict("rm -f *.db", tmp_path)[0] == 0
    assert verdict("rm waystack-dev.db", tmp_path)[0] == 2
    assert verdict(f"cd {PROJECT_ROOT} && rm -f *.db", tmp_path)[0] == 2
