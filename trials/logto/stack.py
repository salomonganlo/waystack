"""The trial's containers, generated settings, and database backup and restore."""

import json
import os
import re
import secrets
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
LOCAL = HERE / ".local"  # gitignored
SETTINGS = LOCAL / "trial-settings"
BACKUP = LOCAL / "backup"

DB_USER = "logto_trial"
RESTORED_VOLUME = "waystack-logto-trial-restored-db"
RESTORED_SERVICES = ("logto-restored", "postgres-restored")

LOCAL_ADDRESSES = {
    "TRIAL_ENDPOINT": "http://localhost:23001",
    "TRIAL_RESOURCE": "http://localhost:23003/mcp",
    "TRIAL_TRUST_PROXY": "0",
}
PUBLIC_ADDRESSES = {
    "TRIAL_ENDPOINT": "https://auth.waystack.trustgoms.com",
    "TRIAL_RESOURCE": "https://api.waystack.trustgoms.com/mcp",
    "TRIAL_TRUST_PROXY": "1",
}


class StackError(Exception):
    """A command or a missing setup step; the message never holds a secret."""


def write_private(path: Path, content: bytes) -> None:
    """Write a file only its owner can read, also when it already exists."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(content)


def save_settings(values: dict[str, str]) -> None:
    for name, value in values.items():
        if not re.fullmatch(r"[\w./:+=-]+", value):
            raise StackError(f"{name} is empty or has a character this file cannot hold")
    write_private(SETTINGS, "".join(f"{k}='{v}'\n" for k, v in values.items()).encode())


def load_settings() -> dict[str, str]:
    if not SETTINGS.exists():
        raise StackError("No settings yet: run `trial.py init` first")
    lines = SETTINGS.read_text().splitlines()
    return {name: value.strip("'") for name, _, value in (line.partition("=") for line in lines)}


def create_settings(*, public: bool) -> None:
    if SETTINGS.exists():
        raise StackError("Settings already exist; `trial.py down` removes them with the data")
    save_settings(
        (PUBLIC_ADDRESSES if public else LOCAL_ADDRESSES)
        | {"TRIAL_DB_PASSWORD": secrets.token_hex(24), "TRIAL_MAIL_KEY": secrets.token_hex(24)}
    )


def compose(*arguments: str, stdin: bytes | None = None, private: bool = False) -> bytes:
    """Run `docker compose` for this trial only and return what it printed.

    `private` keeps the command's error text out of the message: database errors can quote
    password hashes.
    """
    load_settings()  # a clear message instead of Compose's when `init` was skipped
    command = ["docker", "compose", "--env-file", str(SETTINGS), "-f", str(HERE / "compose.yaml")]
    result = subprocess.run(
        [*command, "--profile", "restore", *arguments], input=stdin, capture_output=True
    )
    if result.returncode:
        detail = "" if private else ": " + result.stderr.decode(errors="replace").strip()[-600:]
        raise StackError(f"`docker compose {arguments[0]}` failed{detail}")
    return result.stdout


def start(*services: str) -> None:
    compose("up", "--detach", "--wait", "--wait-timeout", "300", *services)


def stop(service: str) -> None:
    compose("stop", service)


def in_postgres(service: str, *command: str, stdin: bytes | None = None) -> bytes:
    return compose("exec", "-T", service, *command, stdin=stdin, private=True)


def query(sql: str, **variables: str) -> list[str]:
    """Run one query as the database owner; use `:'name'` in `sql` for each variable."""
    options = [part for name, value in variables.items() for part in ("-v", f"{name}={value}")]
    psql = ["psql", "-X", "-U", DB_USER, "-d", "logto", "-At", "-v", "ON_ERROR_STOP=1", *options]
    return in_postgres("postgres", *psql, stdin=sql.encode()).decode().splitlines()


def without_owner_role(roles_sql: str) -> str:
    """Drop the statements about the database owner, which a new Postgres already has."""
    own = re.compile(rf"(CREATE|ALTER) ROLE {DB_USER}\b")
    return "".join(line for line in roles_sql.splitlines(True) if not own.match(line))


def back_up() -> None:
    """Save the database and its roles.

    Logto signs in to Postgres with roles it created itself. Roles belong to the whole Postgres
    server, so `pg_dump` leaves them out: without `roles.sql` a restored Logto cannot start.
    """
    roles = in_postgres("postgres", "pg_dumpall", "-U", DB_USER, "--roles-only")
    write_private(BACKUP / "roles.sql", without_owner_role(roles.decode()).encode())
    dump = in_postgres("postgres", "pg_dump", "-U", DB_USER, "-d", "logto", "--format=custom")
    write_private(BACKUP / "logto.dump", dump)


def restore_to_empty_database() -> None:
    """Load the backup into a new, empty Postgres and start a second Logto on it."""
    remove_restored()
    start("postgres-restored")
    psql = ["psql", "-X", "-q", "-U", DB_USER, "-d", "logto", "-v", "ON_ERROR_STOP=1"]
    in_postgres("postgres-restored", *psql, stdin=(BACKUP / "roles.sql").read_bytes())
    pg_restore = ["pg_restore", "-U", DB_USER, "-d", "logto", "--exit-on-error"]
    in_postgres("postgres-restored", *pg_restore, stdin=(BACKUP / "logto.dump").read_bytes())
    start("logto-restored")


def remove_restored() -> None:
    compose("rm", "--stop", "--force", *RESTORED_SERVICES)
    subprocess.run(["docker", "volume", "rm", "--force", RESTORED_VOLUME], capture_output=True)


def memory() -> dict[str, str]:
    """Memory in use now, per service, as Docker reports it."""
    usage = {}
    for service in ("logto", "postgres"):
        container = compose("ps", "--quiet", service).decode().strip()
        stats = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{json .}}", container],
            capture_output=True,
            check=True,
        )
        usage[service] = json.loads(stats.stdout)["MemUsage"].split(" / ")[0]
    return usage


def tear_down() -> None:
    """Remove this trial's containers, network, volumes and generated files, and nothing else."""
    compose("down", "--volumes", "--timeout", "30")
    shutil.rmtree(LOCAL)
