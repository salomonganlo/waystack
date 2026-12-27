#!/usr/bin/env python3
"""PreToolUse guard on Bash: agent work never touches the developer's database (D34, #258).

Blocks an alembic, seed, migrate, `ai_spending`, `deletion_records`, eval or app-run command, and
python code given on the command line that imports the app, whose effective DATABASE_URL is unset
(the default is the developer's `waystack_dev`) or names `waystack-dev.db` (or the old `waystack.db`). Of alembic,
that is every command that connects, `current`, `check` and `history --indicate-current` too; `heads`,
`history`, `branches` and `show <revision>` only read files. An import of `app.domain` alone
passes: it is plain rules. The URL is the inline `VAR=x` / `env VAR=x` of the command, else an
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
the guard cannot read or a command it cannot parse (it crashes) is blocked. Redirections are
taken off first, wherever they are.

Postgres is an allowlist, where SQLite is a blocklist: an address that does not start with
`sqlite` passes only when it is a loopback host, port 54329 and an agent, scratch or test
database (`_postgres.py` has the names), with no query, no `%` and no variable, and when
neither PGHOSTADDR nor PGSERVICE is set. `make target DATABASE_URL=x` is read too. SQLite
users: an address the hook cannot resolve, such as `DATABASE_URL=$URL`, is blocked as well,
since it may be Postgres (`sqlite:///$PWD/x.db` passes). pytest and `make test` may run with no
address or a SQLite one; a Postgres DATABASE_URL follows the same rule, and TEST_DATABASE_URL
may only name `waystack_test` or `waystack_test_<suffix>`.

The same rule covers the Postgres clients `psql`, `pgcli`, `createdb`, `dropdb`, `pg_restore`,
`pgbench`, `vacuumdb`, `reindexdb`, `clusterdb` and `pg_dump` (it only reads, but not the
developer's data or another product's): they name the host, the port and the database, in
options, an address or PGHOST, PGPORT and PGDATABASE (`psql -l` needs no database).
`createuser`, `dropuser` and `pg_dumpall` act on the whole server, so they are always blocked,
and so are `\\connect` and a CREATE, DROP or ALTER DATABASE that names another database in SQL
the hook can see: every literal text of the pipeline a client is in. `\\!` is always blocked.

Any other command with a client's name as a word is blocked, since it may run it (`find -exec`,
`parallel`, `podman`, `su -c`, `$PSQL` when the line names a client…). The exceptions are the
READERS, which only read or print text or install things, unless a word of theirs runs a
command (RUNS_COMMAND). A substitution inside any command is checked by itself too.
READERS may also contain any address as text; every other command is blocked when its words,
heredoc or variables hold a Postgres address that is not allowed. A DATABASE_URL or
TEST_DATABASE_URL set on the command line is checked whatever the command.

In a container, clients pass only through `docker exec waystack-…` and `docker compose exec`,
where the host and the port may be left out, on this machine's Docker, and in Compose while
`cd`, `-f` and `--project-directory` stay in this repository; never in `docker run`.

`docker compose down -v`, `docker volume rm` of a Waystack volume (or of a name the hook cannot
read), `docker volume prune --all`, `docker system prune --volumes`, `docker run` with a
Waystack volume and changes under /var/lib/postgresql or $PGDATA in a container are blocked:
they could destroy the developer's Postgres data. So are `make seed-docker`, and `docker compose run` or an `exec` of
`seed_demo` outside `app-test` (whatever the project's name): they reset the developer's Docker
data. A plain `docker run` has a volume of its own.

The developer's SQLite file, `waystack-dev.db`, may be read and copied, never changed, moved or
deleted, also by a redirection, `git clean -x` or `git stash --all` (`_sqlite_file.py`).

With no DATABASE_URL, these still reach the developer's database unseen: a script file that
imports the app (`python x.py`, `python < x.py`), code in a shell variable, code that hides its
import (`exec`, `runpy`) or starts another command (`subprocess`), and python under another
tool (`python -m pdb`, `ipython`).

Out of scope, since the hook reads only the command and runs nothing: SQL and commands in files
(`psql -f x.sql`, `bash x.sh`) or built at run time (a client's name in a glob, a variable set
elsewhere, or an alias; SQL that `sed` or a program writes), role changes in SQL, clients not
listed, what `xargs` adds to a client, a volume mounted through a variable, the app run inside
a container (`docker compose exec app alembic …`), a program other than the listed ones that
reads a forbidden address from the session's variables, a file, a pipe, a bare `X=address`
or pieces it joins itself, a `<<` in arithmetic whose word is also a later line, a folder
changed by `env -C`, and what `uv run --env-file` sets for the tests.
"""

from __future__ import annotations

import ast
import getopt
import json
import os
import re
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
    address_problem,
    client_problem,
    is_client,
    mentions_client,
    url_problem,
)
from _sqlite_file import FILE, file_problem
from _shell import (
    ASSIGNMENT,
    HEREDOC_WORD,
    PIPE,
    PLACEHOLDER,
    SHELLS,
    basename,
    fold_heredocs,
    heredoc_body,
    input_last,
    nested_script,
    positional,
    reads_input,
    restore,
    segments,
    standard_input,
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
ALEMBIC_READS = {"current", "check", "ensure_version"}  # they connect too
# So do these when they are asked about the current revision.
ALEMBIC_MAY_READ = {"history", "show", "edit"}
SHOWS_CURRENT = re.compile(r"--i.*|-(?![-r])\w*i\w*|(?:.*\W|-r)?current(?:\W.*)?")
SERVERS = {"uvicorn", "gunicorn", "hypercorn", "granian", "daphne"}
DATABASE_SCRIPTS = {
    "seed_demo",
    "migrate",
    "ai_spending",
    "deletion_records",
    "goal_interpretation",
}
# Modules that can open the database of DATABASE_URL; `app.domain` is plain rules.
OPENS_DATABASE = re.compile(r"(?:app(?!\.domain\b)|scripts|migrations|evals)(?:\..*)?")
IMPORT = re.compile(r"\b(?:from|import|import_module\()[\s'\"]*(?:\w[\w.]*\s*,\s*)*([\w.]+)")
# They only read or print text, or install things: a client's name is data to them.
READERS = set(
    "grep egrep fgrep rg git gh echo printf cat bat sed awk gawk head tail less more man tldr "
    "which type whereis hash ls find tree stat file du df wc sort uniq cut tr tee diff cmp jq yq "
    "curl wget test [ [[ true false : cd pushd popd for case select brew apt apt-get ruff pyright "
    "pytest".split()
)
# Except when a word of theirs matches this: then they run a command.
RUNS_COMMAND = {
    "find": re.compile(r"-(?:exec|ok|delete).*"),
    "sed": re.compile(
        r"(?s:.*)(?:(?:^|[;{}\n/$\d])\s*e(?:\s.*|$)|s(\W)(?:(?!\1).)*\1(?:(?!\1).)*\1\w*e)(?s:.*)"
    ),
    "awk": re.compile(r"(?s:.*)(?:\bsystem\s*\(|\|\s*(?:\"|getline))(?s:.*)"),
    "git": re.compile(r"(?s:bisect|foreach|--exec.*|!.*|alias\..*|[\w-]+(?:\.[\w-]+)+=.*)"),
    "gh": re.compile(r"alias"),
    "rg": re.compile(r"--pre(?:=.*)?"),
}
RUNS_COMMAND["gawk"] = RUNS_COMMAND["awk"]
# They may run what is piped into them, in a way the shell parser does not follow.
MORE_SHELLS = {"ksh", "mksh", "ash", "csh", "tcsh", "fish", "su", "gosu", "runuser"}
UNCLEAR = re.compile(r"[$`*?{]")  # in a command's name: the shell decides what runs
DATA_FOLDER = re.compile(r"/var/lib/postgresql|PGDATA")
OPENERS = {"{", "if", "while", "until", "for", "case", "select"}
CLOSERS = {"}", "fi", "done", "esac"}
GROUP_WORDS = OPENERS | CLOSERS | {"!", "then", "else", "elif", "do"}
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

SEED_TIP = (
    "`app` holds the developer's own Docker data. Use `make seed-docker-test` (the service "
    "`app-test`), or ask the developer to run it."
)
FILE_TIP = (
    "The developer's waystack-dev.db may only be read (`sqlite3 -readonly`) or copied. Work on "
    "waystack-agent.db, and ask the developer to change their own file."
)
SEEDS = re.compile(r"\bseed_demo\b")
TEST_SERVICE = re.compile(r"(?:waystack[-_])?app-test(?:[-_]\d+)?")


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
    """What a command starts from: the watched variables, its folder (None once a `cd` went
    where the guard cannot follow), the whole command line, where it runs, and the text that
    may be piped into it."""

    env: dict[str, str]
    directory: Path | None
    line: str
    place: Place = Place.HOST
    text: str = ""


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


@dataclass(frozen=True)
class PythonCall:
    """What a python command runs: `code` (`-c`), else a `module` (`-m`) or a `script`, with
    the `args` after it; nothing of these when it reads its standard input."""

    code: str = ""
    module: str = ""
    script: str = ""
    args: tuple[str, ...] = ()


def python_call(args: list[str]) -> PythonCall:
    """`args` read as python does, with its bundled flags (`-Bc "..."`) and glued values."""
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        flags = "" if args[i].startswith("--") else args[i][1:]
        for at, flag in enumerate(flags, start=2):
            if flag not in "cmWX":
                continue
            glued = args[i][at:]
            value, after = (glued, i + 1) if glued else ("".join(args[i + 1 : i + 2]), i + 2)
            if flag == "c":
                return PythonCall(code=value)
            if flag == "m":
                return PythonCall(module=value, args=tuple(args[after:]))
            i = after - 1
            break
        i += 1
    script = args[i] if i < len(args) and args[i] != "-" else ""
    return PythonCall(script=script, args=tuple(args[i + 1 :]))


def imports_app(code: str) -> bool:
    """Whether the Python `code` imports a module that can open the database. Text that is not
    Python yet (the shell fills in a variable, or `echo` is in front) is searched instead."""
    try:
        tree = ast.parse(code.strip())
    except (SyntaxError, ValueError):
        return any(map(OPENS_DATABASE.fullmatch, IMPORT.findall(code)))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            package = [f"{node.module}.{alias.name}" for alias in node.names]
            names += package if node.module == "app" else [node.module]
        elif isinstance(node, ast.Call) and "import" in ast.dump(node.func):
            names += [str(arg.value) for arg in node.args if isinstance(arg, ast.Constant)]
    return any(map(OPENS_DATABASE.fullmatch, names))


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


@dataclass(frozen=True)
class DatabaseUse:
    what: str
    opens: bool = True  # False when it only prints its help


def database_use(words: list[str], text: str = "") -> DatabaseUse | None:
    """What the command does to the database its DATABASE_URL names; `text` may be piped into
    it."""
    head, rest = basename(words[0]), words[1:]
    if head.startswith("python"):
        arguments, fed, _ = standard_input(rest)
        call = python_call(arguments)
        code = call.code or ("" if call.module or call.script else fed or text)
        if imports_app(code) or OPENS_DATABASE.fullmatch(call.module):
            return DatabaseUse(f"{head} with an import of the app")
        head = call.module.rsplit(".", 1)[-1] or basename(call.script).rsplit(".", 1)[0]
        rest = list(call.args)
    script = head.removesuffix(".py").rsplit(".", 1)[-1]  # `uv run x.py`, `uv run -m a.x`
    if script in DATABASE_SCRIPTS:
        return DatabaseUse(script)
    if head == "alembic":
        action = (positional(rest, ALEMBIC_VALUE_OPTIONS) or [""])[0]
        if action in ALEMBIC_WRITES:
            return DatabaseUse(f"alembic {action}")
        shown = action in ALEMBIC_MAY_READ and any(map(SHOWS_CURRENT.fullmatch, rest))
        if action in ALEMBIC_READS or shown:
            return DatabaseUse(f"alembic {action}", opens={"-h", "--help"}.isdisjoint(rest))
    if head == "fastapi":
        action = (positional(rest, set()) or [""])[0]
        return DatabaseUse(f"fastapi {action}") if action in {"dev", "run"} else None
    if head in SERVERS:
        return DatabaseUse(head)
    if head == "make" and not dry_run(rest):
        hit = [word for word in positional(rest, set()) if word in MAKE_TARGETS]
        return DatabaseUse(f"make {hit[0]}") if hit else None
    return None


def runs_tests(words: list[str]) -> bool:
    head, rest = basename(words[0]), words[1:]
    if head == "make":
        return "test" in positional(rest, set()) and not dry_run(rest)
    if head.startswith("python"):
        target = python_target(rest)
        return target is not None and target[2] and target[0] in {"pytest", "coverage"}
    return head in {"pytest", "coverage"}


def only_reads(words: list[str]) -> bool:
    """Whether a client's name in `words` is only text to the command."""
    head, rest = basename(words[0]), words[1:]
    if head == "npx":
        return (positional(rest, set()) or [""])[0].startswith("ctx7")
    if head not in READERS:
        return "pytest" in words and runs_tests(words)
    runs = RUNS_COMMAND.get(head)
    return runs is None or not any(map(runs.fullmatch, rest))


def make_override(words: list[str], variable: str = VAR) -> str:
    """The address `make target DATABASE_URL=x` gives its recipes, over the environment's."""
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


def spelled(words: list[str]) -> str:
    """The text of a command: its words and heredocs, with the newlines `echo` prints."""
    return " ".join(heredoc_body(word) or word for word in words).replace("\\n", "\n")


def check_tests(words: list[str], env: dict[str, str]) -> None:
    """Check the addresses the tests see; without one they use temporary SQLite files."""
    for variable in (VAR, TEST_VAR):
        for url in (env[variable], make_override(words, variable)):
            if is_sqlite(url) or not url:
                continue
            problem = url_problem(url, env, tests=variable == TEST_VAR)
            if problem:
                block(f"the {variable} of the tests {problem}", TESTS_TIP)


def check_assigned(assigned: dict[str, str], env: dict[str, str], place: Place) -> None:
    """Check the addresses a command line sets, whatever the command does with them."""
    for name in (VAR, TEST_VAR):
        url = assigned.get(name, "")
        if url and not is_sqlite(url):
            tests, container = name == TEST_VAR, place is not Place.HOST
            problem = url_problem(url, env, tests=tests, container=container)
            if problem:
                block(f"{name} {problem}", TESTS_TIP if tests else DATABASE_TIP)


def check_docker(words: list[str], piped: list[str], session: Session) -> None:
    """Check a docker command: the data it resets, the volumes it deletes and the Postgres client
    it runs."""
    if (
        ("exec" in words or ("run" in words and words[:2] != ["docker", "run"]))
        and SEEDS.search(spelled(words))
        and not any(map(TEST_SERVICE.fullmatch, words))
    ):
        block("`docker` would reset the developer's Docker data", SEED_TIP)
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
        if mentions_client(spelled(words)):
            block(reason, CONTAINER_TIP)
        return
    if run is not None:
        if run.command:
            place = Place.OURS if run.ours else Place.FOREIGN
            check_assigned(run.env, run.env, place)
            inside = replace(session, env=run.env, place=place, directory=run.directory)
            check_command(run.command, piped, inside)
        return
    problem = address_problem(spelled(call.args), container=False)
    if problem:
        block(f"`docker {call.verb}` {problem}")
    if call.verb in {"run", "compose run"} and mentions_client(spelled(call.args)):
        block(
            f"`docker {call.verb}` starts a Postgres client in a new container, where the guard "
            "cannot tell which server it reaches",
            CONTAINER_TIP,
        )


Command = tuple[str, list[str]]  # the operator before it, and its words


def pipelines(commands: list[Command]) -> list[list[Command]]:
    """`commands` cut where a pipeline ends; a group (`{ a; b; } | c`) stays whole."""
    found: list[list[Command]] = [[]]
    depth = 0
    for operator, toks in commands:
        for char in operator:
            if char in "()":
                depth = max(0, depth + (1 if char == "(" else -1))
            elif depth == 0 and found[-1] and not PIPE.search(operator):
                found.append([])
        for tok in toks:
            if tok not in GROUP_WORDS:
                break
            depth = max(0, depth + (tok in OPENERS) - (tok in CLOSERS))
        found[-1].append((operator, toks))
    return found


def check(cmd: str, session: Session) -> None:
    folded = fold_heredocs(cmd)
    for heredoc in HEREDOC_WORD.finditer(folded):
        if heredoc[1]:  # an unquoted delimiter: the shell runs the substitutions of the body
            for command in substitutions(re.sub(r"['\"#]", " ", heredoc_body(heredoc[0]) or ""))[1]:
                check(command, session)
        if heredoc[2]:  # no closing line, so perhaps no heredoc: the next lines are commands
            check(heredoc_body(heredoc[0]) or "", session)
    text, inner = substitutions(folded)
    outer: list[Session] = []  # the sessions to return to after a `( subshell )`
    for pipeline in pipelines(segments(text)):
        commands = [
            (operator, toks, input_last([restore(token, inner) for token in toks]))
            for operator, toks in pipeline
        ]
        piped_text = "\n".join([session.text, *(spelled(words) for _, _, words in commands)])
        producer: list[str] = []
        for operator, toks, command in commands:
            for char in operator:
                if char == "(":
                    outer.append(session)
                elif char == ")" and outer:
                    session = outer.pop()
            for index in PLACEHOLDER.findall(" ".join(toks)):
                check(inner[int(index)], session)
            if session.place is Place.HOST:
                check_redirections([restore(token, inner) for token in toks])
            prefix, rest = unwrap(command, VAR)
            piped, producer = (producer if PIPE.search(operator) else []), rest
            if not rest:
                check_assigned(prefix.assigned, session.env, session.place)
                env = assign(session.env, prefix.assigned, exported=prefix.exported)
                session = replace(session, env=env)
            elif rest[0] in {"cd", "pushd", "popd"}:
                target = (positional(rest[1:], set()) or [""])[0]
                session = replace(session, directory=follow(session.directory, target))
            else:
                check_command(command, piped, replace(session, text=piped_text))


def check_redirections(toks: list[str]) -> None:
    for operator, target in zip(toks, toks[1:]):
        if ">" in operator and set(operator) <= set("<>&|") and FILE.search(target):
            block("a redirection writes to the developer's database file", FILE_TIP)


def check_file(words: list[str], piped: list[str], session: Session, *, from_xargs: bool) -> None:
    """Check that the command leaves the developer's SQLite file as it is."""
    code = ""
    if basename(words[0]).startswith("python"):
        arguments, fed, _ = standard_input(words[1:])
        call = python_call(arguments)
        code = call.code or ("" if call.module or call.script else fed or session.text)
    problem = file_problem(
        words,
        piped,
        session.directory,
        readers=READERS,
        reads=only_reads(words),
        from_xargs=from_xargs,
        code=code,
    )
    if problem:
        block(f"the developer's database file: {problem}", FILE_TIP)


def check_command(command: list[str], piped: list[str], session: Session) -> None:
    """Check one simple command, its redirections off, given the command piped into it."""
    env, place = session.env, session.place
    prefix, rest = unwrap(command, VAR)
    if not standard_input(rest)[0]:
        return  # `env` or `command -v x`, or the `}` of a group
    seen = {name: unwrap(command, name)[0].value(name, env.get(name, "")) for name in WATCHED}
    session = replace(session, env=seen)
    assigned = unwrap(command)[0].assigned  # all of them, those `sudo` drops too
    check_assigned(assigned, seen, place)
    script = nested_script(rest, piped)
    if script is not None:
        check(script, session)
        return
    words, env_file = strip_uv_run(rest)
    if not words:
        return
    tool = basename(words[0])
    if place is Place.HOST:
        wrappers = map(basename, command[: len(command) - len(rest)])
        check_file(words, piped, session, from_xargs="xargs" in wrappers)
        if tool == "make" and "seed-docker" in words and not dry_run(words[1:]):
            block("`make seed-docker` would reset the developer's Docker data", SEED_TIP)
    if is_client(tool):
        if place is Place.FOREIGN:
            block(f"`{tool}` runs in a container that is not surely Waystack's", CONTAINER_TIP)
        problem = client_problem(
            tool, words[1:], session.text, seen, container=place is not Place.HOST
        )
        if problem:
            block(f"`{tool}` {problem}")
        return
    if tool in {"docker", "docker-compose"} and place is Place.HOST:
        check_docker([tool, *words[1:]], piped, session)
        return
    if not only_reads(words):
        check_unknown(words, session)
        problem = address_problem(
            spelled([*words, *assigned.values()]), container=place is not Place.HOST
        )
        if problem:
            block(f"`{tool}` {problem}")
    if place is not Place.HOST:
        return  # the app in a container is out of scope
    if runs_tests(words):
        check_tests(words, seen)
    use = database_use(words, session.text)
    if use is None:
        return
    effective = prefix.value(VAR, "") if env_file else seen[VAR]
    if use.opens and not effective:
        block(f"`{use.what}` with {VAR} unset would use the developer's database")
    if use.opens and any(name in effective for name in FORBIDDEN):
        block(f"`{use.what}` is aimed at the developer's database")
    for url in (effective, make_override(words)):
        problem = url_problem(url, seen) if url and not is_sqlite(url) else None
        if problem:
            block(f"`{use.what}` {problem}")


def check_unknown(words: list[str], session: Session) -> None:
    """Block a command that may run a client, or change Postgres's files in a container."""
    tool, text = basename(words[0]), spelled(words)
    if UNCLEAR.search(words[0]):
        text = session.line
    elif tool in MORE_SHELLS or (tool in SHELLS and reads_input(words[1:])):
        text = session.text
    if mentions_client(text):
        block(f"`{tool}` may run a Postgres client in a way the guard cannot read", CONTAINER_TIP)
    if session.place is not Place.HOST and DATA_FOLDER.search(f"{session.directory} {text}"):
        block(f"`{tool}` may change the files of a Postgres server", VOLUME_TIP)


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
        check(command, Session(env, directory, line=command))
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
