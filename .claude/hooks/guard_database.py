#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34, #258).

Blocks an alembic (upgrade, downgrade, stamp, revision, merge), seed, migrate or app-run
command whose effective DATABASE_URL is unset or names `waystack-dev.db` (or the old
`waystack.db`). The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
earlier `export` in the same command, else the session's environment; `uv run --env-file`
counts as unset unless the URL is inline, and `env -i` and `sudo` (without `-E`,
`--preserve-env`, or a `--preserve-env=LIST` naming it) drop the session's. Only real
command words are inspected: quoted text and heredoc bodies (commit messages, PR bodies)
are data, while these are read as commands: `bash -c "..."` (also `-lc`, `-ec`…), `eval`,
`$(...)` and backticks outside single quotes, `<(...)` and `>(...)` outside quotes, an
`echo`/`printf` piped into a shell, a heredoc or here-string fed to a shell (also
`bash -s args`, `sudo -s`, `sudo -i`) or to a `cat` piped into one, the string of
`env -S`, and the command behind a wrapper (`timeout`, `nohup`, `nice`, `time`,
`caffeinate`, `stdbuf`, `watch`, `xargs`, `env`, `exec`, `command`, `sudo`) or a reserved word
(`if`, `do`, `{`, `!`…). Out of scope: a file or a download piped into a shell (`cat x.sh | bash`,
`curl … | sh`), since the hook cannot see what they send. Read-only commands, pytest (its
tests use temporary SQLite files), `command -v` and `make -n` (also bundled, `-nB`) pass. Input
the guard cannot read or a command it cannot parse (it crashes) is blocked.

Postgres is an allowlist, where SQLite is a blocklist: an address that does not start with
`sqlite` passes only when it is a loopback host, port 54329 and an agent, scratch or test
database (`_postgres.py` has the names), with no query, no `%` and no variable, and when
neither PGHOSTADDR nor PGSERVICE is set. `make target DATABASE_URL=x` is read too. SQLite
users: an address the hook cannot resolve, such as `DATABASE_URL=$URL`, is blocked as well,
since it may be Postgres (`sqlite:///$PWD/x.db` passes). pytest and `make test` may run with no
address or a SQLite one; a Postgres DATABASE_URL follows the same rule, and TEST_DATABASE_URL
may only name `waystack_test` or `waystack_test_<suffix>`.

The same rule covers the Postgres clients `psql`, `createdb`, `dropdb`, `pg_restore`,
`pgbench`, `vacuumdb`, `reindexdb`, `clusterdb` and `pg_dump` (it only reads, but not the
developer's data or another product's): they name the host, the port and the database, in
options, an address or PGHOST, PGPORT and PGDATABASE (`psql -l` needs no database).
`createuser`, `dropuser` and `pg_dumpall` act on the whole server, so they are always blocked,
and so are `\\connect` and a CREATE, DROP or ALTER DATABASE that names another database in SQL
the hook can see. Clients also pass through `docker exec waystack-…` and `docker compose exec`,
where the host and the port may be left out. They are blocked in any other container, in
`docker run`, on another Docker host, behind a command the hook does not know
(`su postgres -c "psql …"`), and in `docker compose` once a `cd`, `-f` or
`--project-directory` leaves this repository.

`docker compose down -v`, `docker volume rm` of a Waystack volume (or of a name the hook cannot
read), `docker volume prune --all` and `docker system prune --volumes` are blocked: they would
destroy the developer's Postgres data.

Out of scope: SQL in a file (`psql -f x.sql`), role changes in SQL, clients not listed, a client
run over `ssh`, options `xargs` adds to a client, and the app run inside a container
(`docker compose exec app alembic …`).
"""

from __future__ import annotations

import getopt
import json
import os
import sys
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _docker import (
    COMPOSE_VARIABLES,
    DOCKER_VARIABLES,
    container_command,
    docker_call,
    follow,
    volume_problem,
)
from _postgres import (
    PORT,
    REDIRECTS,
    VARIABLES,
    client_problem,
    is_client,
    mentions_client,
    url_problem,
)
from _shell import (
    ASSIGNMENT,
    PLACEHOLDER,
    basename,
    fold_heredocs,
    heredoc_body,
    nested_script,
    positional,
    printed,
    restore,
    segments,
    strip_uv_run,
    substitutions,
    unwrap,
)

VAR = "DATABASE_URL"
TEST_VAR = "TEST_DATABASE_URL"  # the database the tests use, when it is not a temporary file
WATCHED = (VAR, TEST_VAR, *VARIABLES, *DOCKER_VARIABLES, *COMPOSE_VARIABLES)
FORBIDDEN = ("waystack-dev.db", "waystack.db")
ALEMBIC_WRITES = {"upgrade", "downgrade", "stamp", "revision", "merge"}
ALEMBIC_VALUE_OPTIONS = {"-c", "--config", "-n", "--name", "-x"}
MAKE_TARGETS = {"dev", "run", "seed", "setup", "migrate"}
DRY_RUN = {"--dry-run", "--just-print", "--recon"}
SWITCH_USER = {"su", "gosu", "runuser"}  # they run a command as another user
MAKE_VALUE_FLAGS = set("CEfIjlOoW")  # in a bundle, the rest of the word is their value


DATABASE_TIP = (
    f"Agent work uses the agent database: prefix the command with "
    f"{VAR}=sqlite:///<checkout>/waystack-agent.db or "
    f"{VAR}=postgresql+psycopg://<user>:<password>@127.0.0.1:{PORT}/waystack_agent "
    f"(psql and the like: -h 127.0.0.1 -p {PORT} -d waystack_agent). waystack-dev.db and "
    "waystack_dev are the developer's."
)
CONTAINER_TIP = (
    "Use `docker compose exec <service> psql -d waystack_agent` in this checkout, or a client on "
    f"this machine with -h 127.0.0.1 -p {PORT} -d waystack_agent."
)
TESTS_TIP = (
    f"Run the tests without it, or with {TEST_VAR}=postgresql+psycopg://<user>:<password>@"
    f"127.0.0.1:{PORT}/waystack_test."
)
VOLUME_TIP = (
    "The developer's Postgres data lives in a volume. Stop the containers without deleting "
    "volumes, and ask the developer to delete one."
)


def block(reason: str, tip: str = DATABASE_TIP) -> None:
    print(f"Blocked by guard_database: {reason}. {tip}", file=sys.stderr)
    sys.exit(2)


class Place(Enum):
    """Where a command runs."""

    HOST = "this machine"
    OURS = "a Waystack container"
    FOREIGN = "another container, or one the guard cannot tell"


@dataclass(frozen=True)
class Session:
    """What a command starts from: the watched variables, where it runs, and its folder (None
    once a `cd` went where the guard cannot follow)."""

    env: dict[str, str]
    place: Place
    directory: Path | None


def python_target(args: list[str]) -> tuple[str, list[str], bool] | None:
    """(module or script, the arguments after it, whether it is a module) of a python call."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-c":
            return None
        if args[i] == "-m" and i + 1 < len(args):
            return args[i + 1], args[i + 2 :], True
        i += 1
    return (args[i], args[i + 1 :], False) if i < len(args) else None


def dry_run(make_args: list[str]) -> bool:
    """Whether make only prints: `-n` alone or bundled (`-nB`), or a long dry-run option."""
    for arg in make_args:
        if arg in DRY_RUN:
            return True
        if arg.startswith("-") and not arg.startswith("--"):
            for flag in arg[1:]:
                if flag == "n":
                    return True
                if flag in MAKE_VALUE_FLAGS:
                    break
    return False


def touches_database(toks: list[str]) -> tuple[str, bool] | None:
    """(what the command is, whether `uv run --env-file` was given) when it writes a database."""
    toks, env_file = strip_uv_run(toks)
    if not toks:
        return None
    head, rest = basename(toks[0]), toks[1:]
    if head.startswith("python"):
        target = python_target(rest)
        if target is None:
            return None
        name = basename(target[0]).rsplit(".", 1)
        stem = name[-1] if target[2] else name[0]
        if stem in {"seed_demo", "migrate"}:
            return stem, env_file
        head, rest = stem, target[1]
    if head == "alembic":
        words = positional(rest, ALEMBIC_VALUE_OPTIONS)
        return (f"alembic {words[0]}", env_file) if words and words[0] in ALEMBIC_WRITES else None
    if head == "fastapi":
        words = positional(rest, set())
        return (f"fastapi {words[0]}", env_file) if words and words[0] in {"dev", "run"} else None
    if head == "uvicorn":
        return "uvicorn", env_file
    if head == "make" and not dry_run(rest):
        hit = [word for word in positional(rest, set()) if word in MAKE_TARGETS]
        return (f"make {hit[0]}", env_file) if hit else None
    return None


def runs_tests(command: list[str]) -> bool:
    words, _ = strip_uv_run(command)
    head, rest = basename(words[0]), words[1:]
    if head.startswith("python"):
        target = python_target(rest)
        return target is not None and basename(target[0]) == "pytest"
    if head == "make":
        return "test" in positional(rest, set()) and not dry_run(rest)
    return head == "pytest"


def make_override(command: list[str], variable: str = VAR) -> str:
    """The address `make target DATABASE_URL=x` gives its recipes, over the environment's."""
    words, _ = strip_uv_run(command)
    if basename(words[0]) != "make":
        return ""
    found = [match[2] for match in map(ASSIGNMENT.match, words) if match and match[1] == variable]
    return found[-1] if found else ""


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def assign(env: dict[str, str], assigned: dict[str, str], *, exported: bool) -> dict[str, str]:
    """The environment after `export A=x`, or after a bare `A=x`, which only changes a variable
    that is already exported. A redirect counts at once: a later `export NAME` is not read."""
    return env | {
        name: value
        for name, value in assigned.items()
        if name in WATCHED
        and (exported or name in REDIRECTS or (env.get(name) and not is_sqlite(value)))
    }


def spelled(words: list[str], piped: list[str]) -> str:
    """Every text a command is given: its words, its heredocs and what `echo` pipes into it."""
    return "\n".join([*(heredoc_body(word) or word for word in words), printed(piped) or ""])


def check_tests(command: list[str], env: dict[str, str]) -> None:
    """Check the addresses the tests see; without one they use temporary SQLite files."""
    for variable in (VAR, TEST_VAR):
        for url in (env[variable], make_override(command, variable)):
            if is_sqlite(url) or not url:
                continue
            problem = url_problem(url, env, tests=variable == TEST_VAR)
            if problem:
                block(f"the {variable} of the tests {problem}", TESTS_TIP)


def check_docker(words: list[str], piped: list[str], session: Session) -> None:
    """Check a docker command: the volumes it deletes and the Postgres client it runs."""
    try:
        call = docker_call(words, session.env, session.directory)
        problem = volume_problem(call)
        if problem:
            block(f"`docker {call.verb}` {problem}", VOLUME_TIP)
        run = container_command(call, session.env)
    except getopt.GetoptError as error:
        reason = f"`docker` has an option the guard cannot read ({error.msg})"
        if {"down", "volume", "prune"} & set(words):
            block(f"{reason} and may delete a volume", VOLUME_TIP)
        if mentions_client(spelled(words, piped)):
            block(reason, CONTAINER_TIP)
        return
    if run is not None:
        if run.command:
            place = Place.OURS if run.ours else Place.FOREIGN
            check_command(run.command, piped, replace(session, env=run.env, place=place))
    elif call.verb in {"run", "compose run"} and mentions_client(spelled(call.args, piped)):
        block(
            f"`docker {call.verb}` starts a Postgres client in a new container, where the guard "
            "cannot tell which server it reaches",
            CONTAINER_TIP,
        )


def check(cmd: str, session: Session) -> None:
    text, inner = substitutions(fold_heredocs(cmd))
    producer: list[str] = []
    for operator, toks in segments(text):
        for token in toks:
            for index in PLACEHOLDER.findall(token):
                check(inner[int(index)], session)
        toks = [restore(token, inner) for token in toks]
        prefix, rest = unwrap(toks, VAR)
        piped, producer = (producer if operator in {"|", "|&"} else []), rest
        if not rest:
            env = assign(session.env, prefix.assigned, exported=prefix.exported)
            session = replace(session, env=env)
        elif rest[0] in {"cd", "pushd", "popd"}:
            target = (positional(rest[1:], set()) or [""])[0]
            session = replace(session, directory=follow(session.directory, target))
        else:
            check_command(toks, piped, session)


def check_command(toks: list[str], piped: list[str], session: Session) -> None:
    """Check one simple command, given what is piped into it."""
    env, place = session.env, session.place
    prefix, rest = unwrap(toks, VAR)
    if not rest:
        return  # `env` or `command -v x` in a container
    seen = {name: unwrap(toks, name)[0].value(name, env.get(name, "")) for name in WATCHED}
    script = nested_script(rest, piped)
    if script is not None:
        check(script, replace(session, env=seen))
        return
    words, _ = strip_uv_run(rest)
    tool = basename(words[0]) if words else ""
    if is_client(tool):
        if place is Place.FOREIGN:
            block(f"`{tool}` runs in a container that is not surely Waystack's", CONTAINER_TIP)
        problem = client_problem(tool, words[1:], piped, seen, container=place is not Place.HOST)
        if problem:
            block(f"`{tool}` {problem}")
        return
    if place is not Place.HOST or tool in SWITCH_USER:
        # `su postgres -c "psql …"` and the like; the app in a container is out of scope.
        if mentions_client(spelled(rest, piped)):
            block(
                f"`{tool}` may run a Postgres client in a way the guard cannot read", CONTAINER_TIP
            )
        return
    if tool in {"docker", "docker-compose"}:
        check_docker([tool, *words[1:]], piped, replace(session, env=seen))
        return
    if words and runs_tests(rest):
        check_tests(rest, seen)
    found = touches_database(rest)
    if found is None:
        return
    what, env_file = found
    effective = prefix.value(VAR, "") if env_file else seen[VAR]
    if not effective:
        block(f"`{what}` with {VAR} unset would use the developer's database")
    if any(name in effective for name in FORBIDDEN):
        block(f"`{what}` is aimed at the developer's database")
    for url in (effective, make_override(rest)):
        problem = url_problem(url, seen) if url and not is_sqlite(url) else None
        if problem:
            block(f"`{what}` {problem}")


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit(0)
    try:
        if data.get("tool_name") != "Bash":
            sys.exit(0)
        env = {name: os.environ.get(name, "") for name in WATCHED}
        directory = Path(data.get("cwd") or Path(__file__).resolve().parent)
        command = (data.get("tool_input") or {}).get("command", "")
        check(command, Session(env, Place.HOST, directory))
    except Exception as error:  # a guard that crashes must not let the command through
        print(
            f"Blocked by guard_database: it could not parse the command ({error!r}). Rerun it "
            f"with an explicit agent {VAR}, or report the command.",
            file=sys.stderr,
        )
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
