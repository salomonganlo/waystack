"""What a `docker` command does to Postgres, for guard_database (#258).

Tells which command runs in which container (`docker exec`, `docker compose exec`), and which
commands delete a named volume. It never asks Docker anything; it reads the disk only to tell
whether a folder belongs to this repository (its worktrees do).
"""

from __future__ import annotations

import getopt
import re
from dataclasses import dataclass
from pathlib import Path

from _shell import positional, standard_input

# Variables that make docker act on another machine, or `docker compose` on another project.
DOCKER_VARIABLES = ("DOCKER_HOST", "DOCKER_CONTEXT")
COMPOSE_VARIABLES = ("COMPOSE_PROJECT_NAME", "COMPOSE_FILE")
OURS = re.compile(r"waystack(?:[-_][A-Za-z0-9_.-]+)?")  # a container or project name
# A named volume of this project in `-v name:/path` or `--mount source=name`; a path has a `/`.
WAYSTACK_VOLUME = re.compile(
    r"(?:-\w*v=?|--volume=)?[\w.-]*waystack[\w.-]*:/.*"
    r"|.*\b(?:src|source)=[\w.-]*waystack[\w.-]*(?:,.*)?"
)
UNRESOLVED = re.compile(r"[$`*?\[{]")  # the shell would change this path

DOCKER_OPTIONS = (
    "H:c:l:Dv",
    "host= context= config= log-level= debug version tls tlsverify tlscacert= tlscert= tlskey=",
)
COMPOSE_OPTIONS = (
    "f:p:",
    "file= project-name= project-directory= profile= env-file= parallel= progress= ansi= "
    "all-resources compatibility dry-run verbose",
)
EXEC_OPTIONS = (
    "de:itTu:w:",
    "detach detach-keys= env= env-file= index= interactive no-tty no-TTY privileged tty "
    "user= workdir=",
)
DOWN_OPTIONS = ("vt:", "volumes remove-orphans rmi= timeout= wait help")
PRUNE_OPTIONS = ("af", "all force filter= help")

Options = list[tuple[str, str]]


@dataclass(frozen=True)
class DockerCall:
    verb: str  # "exec", "compose down", "volume rm"…
    args: list[str]
    ours: bool  # whether it stays on this machine and in the Waystack Compose project


@dataclass(frozen=True)
class ContainerCommand:
    command: list[str]
    env: dict[str, str]  # only what `-e` gives: the session's variables stay outside
    ours: bool
    directory: Path | None  # the container's, when `-w` gives it


def follow(directory: Path | None, target: str) -> Path | None:
    """The folder or file `target` names from `directory`, or None when the guard cannot tell."""
    if target in {"", "-"} or UNRESOLVED.search(target):
        return None
    if directory is None and not target.startswith("/"):
        return None
    try:
        return (Path(directory or "/") / Path(target).expanduser()).resolve()
    except RuntimeError:  # `~someone`
        return None


def git_folder(path: Path) -> Path | None:
    """The `.git` folder of the repository `path` is in; a worktree gives its repository's."""
    for folder in (path, *path.parents):
        marker = folder / ".git"
        if marker.is_dir():
            return marker.resolve()
        if marker.is_file():
            pointed = Path(marker.read_text().removeprefix("gitdir:").strip())
            return (folder / pointed).resolve().parent.parent
    return None


def in_repository(path: Path | None) -> bool:
    own = git_folder(Path(__file__).resolve().parent)
    return path is not None and own is not None and git_folder(path) == own


def options(
    args: list[str], spec: tuple[str, str], *, anywhere: bool = False
) -> tuple[Options, list[str]]:
    """The options of `args` and the rest; `anywhere` also finds those after an operand."""
    read = getopt.gnu_getopt if anywhere else getopt.getopt
    found, rest = read(args, spec[0], spec[1].split())
    return found, rest


def docker_call(words: list[str], env: dict[str, str], directory: Path | None) -> DockerCall:
    """The docker or docker-compose command `words`, run in `directory` (None: unknown).
    Raises GetoptError when unreadable."""
    ours, args = not any(env.get(name) for name in DOCKER_VARIABLES), ["compose", *words[1:]]
    if words[0] == "docker":
        found, args = options(words[1:], DOCKER_OPTIONS)
        ours = ours and not {"-H", "--host", "-c", "--context"} & {name for name, _ in found}
    if args[:1] == ["compose"]:
        found, args = options(args[1:], COMPOSE_OPTIONS)
        ours = ours and in_repository(directory)
        ours = ours and not any(env.get(name) for name in COMPOSE_VARIABLES)
        for name, value in found:
            if name in {"-p", "--project-name"}:
                ours = ours and OURS.fullmatch(value) is not None
            elif name in {"-f", "--file", "--project-directory"}:
                ours = ours and in_repository(follow(directory, value))
        args = [f"compose {args[0]}", *args[1:]] if args else []
    elif args[:1] in (["volume"], ["system"]) and len(args) > 1:
        args = [f"{args[0]} {args[1]}", *args[2:]]
    elif args[:1] == ["container"]:
        args = args[1:]
    return DockerCall(args[0] if args else "", args[1:], ours)


def container_command(call: DockerCall, env: dict[str, str]) -> ContainerCommand | None:
    """The command an `exec` runs in a container, or None for any other docker command."""
    if call.verb not in {"exec", "compose exec"}:
        return None
    found, words = options(call.args, EXEC_OPTIONS)
    ours = call.ours
    if call.verb == "exec":
        ours = ours and bool(words) and OURS.fullmatch(words[0]) is not None
    inside: dict[str, str] = {}
    directory = None
    for option, value in found:
        if option in {"-e", "--env"}:
            name, given, text = value.partition("=")
            inside[name] = text if given else env.get(name, "")
        if option in {"-w", "--workdir"}:
            directory = Path(value)
        ours = ours and option != "--env-file"  # the hook does not see what it sets
    return ContainerCommand(words[1:], inside, ours, directory)


def volume_problem(call: DockerCall) -> str | None:
    """Why the command could change the volume that holds the developer's Postgres data."""
    args, _, _ = standard_input(call.args)
    if call.verb == "compose down":
        found, _ = options(args, DOWN_OPTIONS, anywhere=True)
        return "deletes the project's volumes" if {"-v", "--volumes"} & dict(found).keys() else None
    if call.verb in {"volume rm", "volume remove"}:
        names = positional(args, set())
        if not names or any("waystack" in n or not re.fullmatch(r"[\w.-]+", n) for n in names):
            return "deletes a Waystack volume, or one the guard cannot tell"
    if call.verb == "volume prune":
        found, _ = options(args, PRUNE_OPTIONS, anywhere=True)
        if {"-a", "--all", "--filter"} & dict(found).keys():
            return "deletes every unused named volume"
    if call.verb == "system prune" and any(arg.startswith("--vol") for arg in args):
        return "deletes unused volumes"
    if call.verb in {"run", "create", "compose run"} and (
        any(map(WAYSTACK_VOLUME.fullmatch, args))
        or ("--volumes-from" in " ".join(args) and "waystack" in " ".join(args))
    ):
        return "opens a Waystack volume in another container"
    return None
