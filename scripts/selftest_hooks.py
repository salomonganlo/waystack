#!/usr/bin/env python3
"""Self-test for the Claude Code guard hooks.

    python3 scripts/selftest_hooks.py

Feeds sample hook payloads to each guard and checks the exit code
(2 = blocked, 0 = allowed). Uses fake values only.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / ".claude" / "hooks"
FAKE_OPENAI = (
    "sk-" + "A1b2C3d4" * 4
)  # built at runtime so this file has no key-shaped literal

BASH = "Bash"
CASES: list[tuple[str, str, dict[str, object], int]] = [
    # guard_secrets
    ("guard_secrets.py", BASH, {"command": "cat .env"}, 2),
    ("guard_secrets.py", BASH, {"command": "cat .env.local"}, 2),
    ("guard_secrets.py", BASH, {"command": "grep KEY .env"}, 2),
    ("guard_secrets.py", BASH, {"command": "printenv"}, 2),
    ("guard_secrets.py", BASH, {"command": "echo $OPENAI_API_KEY"}, 2),
    (
        "guard_secrets.py",
        BASH,
        {"command": f"curl -H 'Authorization: Bearer {FAKE_OPENAI}' x"},
        2,
    ),
    # Every way to read an env file (#254); tests/unit/test_guard_secrets.py has the variants.
    ("guard_secrets.py", BASH, {"command": "cat frontend/.env"}, 2),
    ("guard_secrets.py", BASH, {"command": "cat < .env"}, 2),
    ("guard_secrets.py", BASH, {"command": "echo $(<.env)"}, 2),
    ("guard_secrets.py", BASH, {"command": "cp .env copy.txt"}, 2),
    ("guard_secrets.py", BASH, {"command": "set -a; . ./.env"}, 2),
    ("guard_secrets.py", BASH, {"command": "python3 -c \"open('.env').read()\""}, 2),
    ("guard_secrets.py", BASH, {"command": "node -e \"fs.readFileSync('.env')\""}, 2),
    ("guard_secrets.py", BASH, {"command": "python3 <<'EOF'\nopen('.env').read()\nEOF"}, 2),
    ("guard_secrets.py", BASH, {"command": 'bash -c "cat .env"'}, 2),
    ("guard_secrets.py", BASH, {"command": "eval 'cat .env'"}, 2),
    ("guard_secrets.py", BASH, {"command": "timeout 5 cat .env"}, 2),
    ("guard_secrets.py", BASH, {"command": "echo 'cat .env' | bash"}, 2),
    ("guard_secrets.py", BASH, {"command": "grep -rn API_KEY ."}, 2),
    ("guard_secrets.py", "Read", {"file_path": str(ROOT / ".env")}, 2),
    ("guard_secrets.py", "Read", {"file_path": str(ROOT / "frontend/.env.local")}, 2),
    ("guard_secrets.py", "Grep", {"pattern": "KEY", "path": ".env"}, 2),
    ("guard_secrets.py", BASH, {}, 2),  # a call the guard cannot read is blocked
    # Templates stay readable, and text or a search pattern is not a read.
    ("guard_secrets.py", "Read", {"file_path": str(ROOT / ".env.example")}, 0),
    ("guard_secrets.py", "Read", {"file_path": str(ROOT / "app/config.py")}, 0),
    ("guard_secrets.py", BASH, {"command": "cat < .env.example"}, 0),
    ("guard_secrets.py", BASH, {"command": "grep -rn '\\.env' app"}, 0),
    ("guard_secrets.py", BASH, {"command": "ls -A | grep -v '^\\.env'"}, 0),
    ("guard_secrets.py", BASH, {"command": "git commit -m 'Block the head of .env'"}, 0),
    (
        "guard_secrets.py",
        BASH,
        {"command": "git commit -F - <<'MSG'\nGuard\n\ncat .env\nMSG"},
        0,
    ),
    ("guard_secrets.py", BASH, {"command": "cat .env.example"}, 0),
    (
        "guard_secrets.py",
        BASH,
        {"command": "cat > .gitignore <<EOF\n.env\n.env.*\nEOF"},
        0,
    ),
    ("guard_secrets.py", BASH, {"command": "uv run pytest -q"}, 0),
    (
        "guard_secrets.py",
        "Write",
        {"file_path": str(ROOT / ".env"), "content": "X=1"},
        2,
    ),
    (
        "guard_secrets.py",
        "Write",
        {"file_path": str(ROOT / ".env.example"), "content": "OPENAI_API_KEY="},
        0,
    ),
    (
        "guard_secrets.py",
        "Write",
        {"file_path": str(ROOT / "app/config.py"), "content": f"KEY = '{FAKE_OPENAI}'"},
        2,
    ),
    (
        "guard_secrets.py",
        "Write",
        {
            "file_path": str(ROOT / "tests/fixtures/keys.py"),
            "content": f"K='{FAKE_OPENAI}'",
        },
        0,
    ),
    (
        "guard_secrets.py",
        "Edit",
        {"file_path": str(ROOT / "app/x.py"), "new_string": "api_key: SecretStr"},
        0,
    ),
    # The generated secrets of the Logto trial (#255).
    ("guard_secrets.py", BASH, {"command": "cat trials/logto/.local/secrets.json"}, 2),
    ("guard_secrets.py", "Read", {"file_path": str(ROOT / "trials/logto/.local/x")}, 2),
    ("guard_secrets.py", BASH, {"command": "cat trials/logto/README.md"}, 0),
    ("guard_secrets.py", BASH, {"command": "grep -rn API_KEY . --exclude-dir='.*'"}, 2),
    # guard_git
    ("guard_git.py", BASH, {"command": "git rebase -i HEAD~2"}, 2),
    ("guard_git.py", BASH, {"command": "git -C . rebase main"}, 2),
    ("guard_git.py", BASH, {"command": "git pull --rebase"}, 2),
    ("guard_git.py", BASH, {"command": "git commit --amend --no-edit"}, 2),
    ("guard_git.py", BASH, {"command": "git push --force-with-lease origin main"}, 2),
    ("guard_git.py", BASH, {"command": "git push origin +main"}, 2),
    ("guard_git.py", BASH, {"command": "git add . && git push -f"}, 2),
    ("guard_git.py", BASH, {"command": "git reset --hard HEAD~1"}, 2),
    ("guard_git.py", BASH, {"command": "git merge --squash feature"}, 2),
    ("guard_git.py", BASH, {"command": "git config pull.rebase true"}, 2),
    ("guard_git.py", BASH, {"command": "git flow feature finish -S x"}, 2),
    ("guard_git.py", BASH, {"command": "gh pr merge 3 --squash"}, 2),
    ("guard_git.py", BASH, {"command": "bash -c 'git rebase main'"}, 2),
    ("guard_git.py", BASH, {"command": "git commit -m 'msg'"}, 0),
    ("guard_git.py", BASH, {"command": "git push origin develop"}, 0),
    ("guard_git.py", BASH, {"command": "git log --oneline --grep=Guard"}, 0),
    ("guard_git.py", BASH, {"command": "git revert HEAD"}, 0),
    # Text that only mentions a command; tests/unit/test_guard_git.py has the variants.
    ("guard_git.py", BASH, {"command": "git commit -m 'Keep force pushes out'"}, 0),
    ("guard_git.py", BASH, {"command": "git push origin --delete develop"}, 2),
    ("guard_git.py", BASH, {"command": "git push origin --delete old-branch"}, 2),
    # The same through GitHub, and a push without its checks (#255).
    ("guard_git.py", BASH, {"command": "gh pr merge 3 --merge --delete-branch"}, 2),
    ("guard_git.py", BASH, {"command": "gh pr merge 3 --squash"}, 2),
    ("guard_git.py", BASH, {"command": "gh pr merge 3 --merge"}, 0),
    ("guard_git.py", BASH, {"command": "gh api -X DELETE repos/o/r/git/refs/heads/x"}, 2),
    ("guard_git.py", BASH, {"command": "gh api -X PUT repos/o/r/pulls/3/merge -f merge_method=squash"}, 2),
    ("guard_git.py", BASH, {"command": "gh release delete v0.0.4 --cleanup-tag"}, 2),
    ("guard_git.py", BASH, {"command": "gh repo delete o/r --yes"}, 2),
    ("guard_git.py", BASH, {"command": "git push --no-verify"}, 2),
    ("guard_git.py", BASH, {"command": "gh pr close 3 --delete-branch"}, 2),
    ("guard_git.py", BASH, {"command": "git config --unset core.hooksPath"}, 2),
    ("guard_git.py", BASH, {"command": "git config core.hooksPath .githooks"}, 0),
    # guard_database (#258); tests/unit/test_guard_database.py has the variants.
    (
        "guard_database.py",
        BASH,
        {"command": "DATABASE_URL=postgresql://127.0.0.1:54329/waystack_dev uv run alembic upgrade head"},
        2,
    ),
    (
        "guard_database.py",
        BASH,
        {"command": "DATABASE_URL=postgresql://db.example.com/waystack_agent make migrate"},
        2,
    ),
    (
        "guard_database.py",
        BASH,
        {"command": "DATABASE_URL=postgresql://127.0.0.1:54329/waystack_agent uv run alembic upgrade head"},
        0,
    ),
    (
        "guard_database.py",
        BASH,
        {"command": "DATABASE_URL=sqlite:///waystack-dev.db make migrate"},
        2,
    ),
    (
        "guard_database.py",
        BASH,
        {"command": "DATABASE_URL=sqlite:///waystack-agent.db make migrate"},
        0,
    ),
    ("guard_database.py", BASH, {"command": "uv run alembic current"}, 2),
    ("guard_database.py", BASH, {"command": "uv run python scripts/ai_spending.py"}, 2),
    ("guard_database.py", BASH, {"command": "uv run python scripts/deletion_records.py --save x"}, 2),
    ("guard_database.py", BASH, {"command": "uv run python -c 'import app.main'"}, 2),
    ("guard_database.py", BASH, {"command": "uv run alembic heads"}, 0),
    ("guard_database.py", BASH, {"command": "dropdb -h 127.0.0.1 -p 54329 waystack_dev"}, 2),
    ("guard_database.py", BASH, {"command": "psql -h 127.0.0.1 -p 54329 -d waystack_scratch"}, 0),
    (
        "guard_database.py",
        BASH,
        {"command": "docker exec other-postgres-1 psql -d waystack_scratch"},
        2,
    ),
    ("guard_database.py", BASH, {"command": "docker compose exec db psql -d waystack_scratch"}, 0),
    ("guard_database.py", BASH, {"command": "docker compose down -v"}, 2),
    ("guard_database.py", BASH, {"command": "docker compose down"}, 0),
    # The developer's Docker data and SQLite file (#255).
    ("guard_database.py", BASH, {"command": "make seed-docker"}, 2),
    ("guard_database.py", BASH, {"command": "docker compose run --rm app python scripts/seed_demo.py --yes"}, 2),
    ("guard_database.py", BASH, {"command": "make seed-docker-test"}, 0),
    ("guard_database.py", BASH, {"command": "rm -f waystack-dev.db"}, 2),
    ("guard_database.py", BASH, {"command": "sqlite3 waystack-dev.db 'delete from developer'"}, 2),
    ("guard_database.py", BASH, {"command": "sqlite3 waystack-dev.db 'select 1'"}, 0),
    ("guard_database.py", BASH, {"command": "rm -f waystack-agent.db"}, 0),
    ("guard_database.py", BASH, {"command": "git clean -fdx"}, 2),
    ("guard_database.py", BASH, {"command": "git clean -fd"}, 0),
    # guard_readonly
    (
        "guard_readonly.py",
        "Edit",
        {"file_path": str(ROOT / "docs/CHALLENGE.md"), "new_string": "x"},
        2,
    ),
    (
        "guard_readonly.py",
        "Edit",
        {"file_path": str(ROOT / ".worklog/README.md"), "new_string": "x"},
        0,
    ),
    ("guard_readonly.py", BASH, {"command": "sed -i '' 's/a/b/' STACK_TIERS.md"}, 2),
    ("guard_readonly.py", BASH, {"command": "echo x >> docs/CHALLENGE.md"}, 2),
    ("guard_readonly.py", BASH, {"command": "cat docs/CHALLENGE.md"}, 0),
    # The skill graph changes on a branch; scripts/check_skill_ids.py checks its IDs.
    (
        "guard_readonly.py",
        "Edit",
        {"file_path": str(ROOT / "skills.json"), "new_string": "x"},
        0,
    ),
    (
        "guard_readonly.py",
        "Write",
        {"file_path": str(ROOT / "app/graph.py"), "content": "x"},
        0,
    ),
]


def run_hook(script: str, tool: str, tool_input: dict[str, object]) -> int:
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    return subprocess.run(
        [sys.executable, str(HOOKS / script)],
        input=payload,
        text=True,
        capture_output=True,
        env={"CLAUDE_PROJECT_DIR": str(ROOT), "PATH": "/usr/bin:/bin"},
        check=False,
    ).returncode


def main() -> int:
    failures = 0
    for script, tool, ti, want in CASES:
        got = run_hook(script, tool, ti)
        ok = got == want
        failures += not ok
        label = ti.get("command") or ti.get("file_path")
        print(
            f"{'ok  ' if ok else 'FAIL'} {script:18} {tool:6} want={want} got={got} {str(label)[:60]!r}"
        )
    print(f"\n{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
