"""Detected skills: public GitHub clues mapped to skill graph skills or custom skills.

Pure functions only; the GitHub client gathers the `Repo` data whose clues this module reads.
"""

import json
import math
import re
import tomllib
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final

from app.domain.profile import MAX_YEARS, Level, whole_years
from app.domain.skill_graph import SkillGraph, skill_name_key

DAYS_PER_YEAR = 365.25

# GitHub's rule: 1 to 39 letters, digits or single hyphens, not starting or ending with one.
_USERNAME = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9])*")
MAX_USERNAME = 39


def is_github_username(username: str) -> bool:
    return len(username) <= MAX_USERNAME and _USERNAME.fullmatch(username) is not None


class FailureCause(StrEnum):
    """Why GitHub did not serve a user's listing, or one repository."""

    RATE_LIMIT = "rate limit"
    NOT_FOUND = "not found"
    SERVER_ERROR = "server error"
    TIMEOUT = "timeout"
    OTHER = "other"


_REFUSED: Final[Mapping[FailureCause, str]] = {
    FailureCause.RATE_LIMIT: (
        "GitHub is limiting requests from this server right now. Try again in a while,"
        " or add your skills by hand."
    ),
    FailureCause.NOT_FOUND: (
        "No public GitHub user has that username. Check the spelling, or add your skills by hand."
    ),
    FailureCause.SERVER_ERROR: (
        "GitHub had an error on its side. Try again later, or add your skills by hand."
    ),
    FailureCause.TIMEOUT: "GitHub took too long to answer. Try again, or add your skills by hand.",
    FailureCause.OTHER: (
        "GitHub could not be reached or gave an unexpected answer."
        " You can still add your skills by hand."
    ),
}
_UNREAD_REPO: Final[Mapping[FailureCause, str]] = {
    FailureCause.RATE_LIMIT: "GitHub is limiting requests from this server",
    FailureCause.NOT_FOUND: "not found on GitHub",
    FailureCause.SERVER_ERROR: "GitHub had an error on its side",
    FailureCause.TIMEOUT: "GitHub took too long to answer",
    FailureCause.OTHER: "GitHub could not be reached or gave an unexpected answer",
}
_TOKEN_HINT = " This server has no GitHub token: setting GITHUB_TOKEN raises the hourly limit."


def _token_hint(causes: Collection[FailureCause], *, token_set: bool) -> str:
    """A token only helps against a rate limit, and only when none is set."""
    return _TOKEN_HINT if FailureCause.RATE_LIMIT in causes and not token_set else ""


def refused_import_notice(cause: FailureCause, *, token_set: bool) -> str:
    """What to say when GitHub did not list the user's repositories at all."""
    return _REFUSED[cause] + _token_hint([cause], token_set=token_set)


def partial_import_notice(
    failures: Collection[FailureCause], *, repos_read: int, token_set: bool
) -> str | None:
    """What to say about the repositories left out, one cause per repository in `failures`;
    None when every repository was read."""
    if not failures:
        return None
    counts = Counter(failures)
    reasons = "; ".join(
        reason if len(counts) == 1 else f"{reason} ({counts[cause]})"
        for cause, reason in _UNREAD_REPO.items()
        if cause in counts
    )
    if repos_read:
        total = repos_read + len(failures)
        notice = (
            f"{len(failures)} of {total} repositories could not be read,"
            f" so some skills may be missing: {reasons}."
        )
    else:
        notice = f"No repository could be read: {reasons}. You can still add your skills by hand."
    return notice + _token_hint(failures, token_set=token_set)


class Signal(StrEnum):
    LANGUAGE = "language"
    DEPENDENCY = "dependency"
    FILE = "file"
    TOPIC = "topic"


@dataclass(frozen=True, slots=True)
class Repo:
    """What one public repository shows: languages (bytes), topics, and root files."""

    name: str
    pushed_at: datetime
    languages: Mapping[str, int]
    topics: tuple[str, ...]
    files: Mapping[str, str]  # path -> content ("" when only its presence matters)


@dataclass(frozen=True, slots=True)
class Clue:
    repo: str
    signal: Signal
    detail: str

    def __str__(self) -> str:
        return f"{self.repo}: {self.signal}, {self.detail}"


@dataclass(frozen=True, slots=True)
class DetectedSkill:
    name: str
    skill_id: int | None  # None for a custom skill
    clues: tuple[Clue, ...]
    level: Level
    years: int


@dataclass(frozen=True, slots=True)
class _NamedClue:
    """One clue pointing at a skill name."""

    name: str
    clue: Clue


# GitHub "languages" that are build or template tooling, not skills.
NOT_SKILLS = frozenset({"Batchfile", "Jinja", "Makefile", "Mako", "Procfile", "Roff", "Smarty"})


# GitHub language names that differ from the graph skill's name.
LANGUAGE_ALIASES: Final[Mapping[str, str]] = {
    "Dockerfile": "Docker",
    "Go": "Golang",
    "HCL": "Terraform",
    "Jupyter Notebook": "Python",
    "Less": "CSS",
    "SCSS": "CSS",
    "Shell": "Bash",
    "Vue": "Vue.js",
}


def _language_clues(repo: Repo) -> Iterable[_NamedClue]:
    total = sum(repo.languages.values()) or 1
    for language, size in repo.languages.items():
        if language in NOT_SKILLS:
            continue
        share = size / total
        clue = Clue(repo.name, Signal.LANGUAGE, f"{language}, {share:.0%} of bytes")
        yield _NamedClue(LANGUAGE_ALIASES.get(language, language), clue)


PYTHON_PACKAGES: Final[Mapping[str, str]] = {
    "boto3": "AWS",
    "django": "Django",
    "fastapi": "FastAPI",
    "flask": "Flask",
    "langchain": "LangChain",
    "numpy": "NumPy",
    "openai": "OpenAI API",
    "pandas": "Pandas",
    "playwright": "Playwright",
    "psycopg": "PostgreSQL",
    "psycopg2": "PostgreSQL",
    "psycopg2-binary": "PostgreSQL",
    "pyjwt": "JWT",
    "pymongo": "MongoDB",
    "redis": "Redis",
    "selenium": "Selenium",
}
NPM_PACKAGES: Final[Mapping[str, str]] = {
    "@angular/core": "Angular",
    "@nestjs/core": "Nest.js",
    "@playwright/test": "Playwright",
    "bootstrap": "Bootstrap",
    "cypress": "Cypress",
    "express": "Express.js",
    "firebase": "Firebase",
    "graphql": "GraphQL",
    "jest": "Jest",
    "jquery": "jQuery",
    "jsonwebtoken": "JWT",
    "mongoose": "MongoDB",
    "mysql2": "MySQL",
    "next": "Next.js",
    "openai": "OpenAI API",
    "pg": "PostgreSQL",
    "react": "React.js",
    "react-native": "React Native",
    "tailwindcss": "Tailwind",
    "typescript": "TypeScript",
    "vite": "Vite",
    "vue": "Vue.js",
}
COMPOSER_PACKAGES: Final[Mapping[str, str]] = {"laravel/framework": "Laravel"}
JVM_PACKAGES: Final[Mapping[str, str]] = {"spring-boot": "Spring Boot"}

_REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _requirement_name(requirement: str) -> str | None:
    """The normalised package name of a PEP 508 requirement ("FastAPI[all]>=1" → "fastapi")."""
    match = _REQUIREMENT_NAME.match(requirement.strip())
    return match.group().casefold().replace("_", "-") if match else None


def _pyproject_requirements(content: str) -> Iterator[str]:
    data = tomllib.loads(content)
    project = data.get("project", {})
    yield from project.get("dependencies", [])
    for group in [
        *project.get("optional-dependencies", {}).values(),
        *data.get("dependency-groups", {}).values(),
    ]:
        yield from (item for item in group if isinstance(item, str))
    poetry = data.get("tool", {}).get("poetry", {})
    yield from poetry.get("dependencies", {})
    for group in poetry.get("group", {}).values():
        yield from group.get("dependencies", {})


def _python_packages(path: str, content: str) -> set[str]:
    requirements = (
        _pyproject_requirements(content)
        if path == "pyproject.toml"
        else (line for line in content.splitlines() if not line.lstrip().startswith(("#", "-")))
    )
    return {name for item in requirements if (name := _requirement_name(item))}


def _json_keys(content: str, *sections: str) -> set[str]:
    data = json.loads(content)
    return {name for section in sections for name in data.get(section, {})}


def _manifest_packages(path: str, content: str) -> tuple[set[str], Mapping[str, str]]:
    """The packages a manifest declares, and the table mapping them to skill names."""
    match path:
        case "pyproject.toml" | "requirements.txt":
            return _python_packages(path, content), PYTHON_PACKAGES
        case "package.json":
            packages = _json_keys(content, "dependencies", "devDependencies", "peerDependencies")
            return packages, NPM_PACKAGES
        case "composer.json":
            return _json_keys(content, "require", "require-dev"), COMPOSER_PACKAGES
        case "pom.xml" | "build.gradle":
            return {name for name in JVM_PACKAGES if name in content}, JVM_PACKAGES
        case _:
            return set(), {}


def _dependency_clues(repo: Repo) -> Iterable[_NamedClue]:
    for path, content in repo.files.items():
        try:
            packages, table = _manifest_packages(path, content)
        # A malformed manifest says nothing; nor does one nested deeper than Python reads.
        except (ValueError, AttributeError, TypeError, RecursionError):
            continue
        for package in sorted(packages & table.keys()):
            yield _NamedClue(
                table[package],
                Clue(repo.name, Signal.DEPENDENCY, f"{path} depends on {package}"),
            )


# Root files whose presence alone points at a skill.
FILE_SKILLS: Final[Mapping[str, str]] = {
    "build.gradle": "Java",
    "Cargo.toml": "Rust",
    "compose.yaml": "Docker",
    "compose.yml": "Docker",
    "composer.json": "PHP",
    "docker-compose.yaml": "Docker",
    "docker-compose.yml": "Docker",
    "Dockerfile": "Docker",
    "Gemfile": "Ruby",
    "go.mod": "Golang",
    "package.json": "JavaScript",
    "pom.xml": "Java",
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
}
WORKFLOWS_DIR = ".github/workflows/"


# Manifests whose content is read for dependencies; for other clue files presence is enough.
READ_MANIFESTS = frozenset(
    {
        "build.gradle",
        "composer.json",
        "package.json",
        "pom.xml",
        "pyproject.toml",
        "requirements.txt",
    }
)


def is_workflow(path: str) -> bool:
    return path.startswith(WORKFLOWS_DIR) and path.endswith((".yml", ".yaml"))


def is_clue_file(path: str) -> bool:
    """A root file or workflow that detection looks at (the client fetches only these)."""
    return path in FILE_SKILLS or is_workflow(path)


def _file_clues(repo: Repo) -> Iterable[_NamedClue]:
    for path in repo.files:
        if skill := FILE_SKILLS.get(path):
            yield _NamedClue(skill, Clue(repo.name, Signal.FILE, path))
        elif is_workflow(path):
            yield _NamedClue("GitHub Actions", Clue(repo.name, Signal.FILE, f"workflow {path}"))


# Topics that name a graph skill differently than its compacted name.
TOPIC_ALIASES: Final[Mapping[str, str]] = {
    "dotnet": ".NET",
    "gcp": "Google Cloud",
    "go": "Golang",
    "k8s": "Kubernetes",
    "postgres": "PostgreSQL",
    "react": "React.js",
    "tailwindcss": "Tailwind",
    "vue": "Vue.js",
}


def _compact(name: str) -> str:
    """Lower-case letters, digits, + and # only: Next.js, next-js and nextjs are one key."""
    return re.sub(r"[^a-z0-9+#]", "", name.casefold())


def _topic_clues(repo: Repo, graph: SkillGraph) -> Iterable[_NamedClue]:
    """Topics are free tags: only those naming a graph skill are clues."""
    by_compact = {_compact(skill.name): skill.name for skill in graph}
    for topic in repo.topics:
        if skill := TOPIC_ALIASES.get(topic) or by_compact.get(_compact(topic)):
            yield _NamedClue(skill, Clue(repo.name, Signal.TOPIC, topic))


def _clues(repo: Repo, graph: SkillGraph) -> Iterator[_NamedClue]:
    yield from _language_clues(repo)
    yield from _topic_clues(repo, graph)
    yield from _dependency_clues(repo)
    yield from _file_clues(repo)


def suggested_level(repo_count: int) -> Level:
    """1 repo → Beginner, 2 to 4 → Intermediate, 5 or more → Advanced; never Expert."""
    if repo_count >= 5:
        return Level.ADVANCED
    return Level.INTERMEDIATE if repo_count >= 2 else Level.BEGINNER


def suggested_years(pushes: Collection[datetime]) -> int:
    """The span from the earliest to the latest push, rounded to the nearest half year, then
    to whole years (`whole_years`) and capped."""
    span = (max(pushes) - min(pushes)).days / DAYS_PER_YEAR
    # Half up (2.25 → 2.5); round() would round half to even.
    return min(whole_years(math.floor(span * 2 + 0.5) / 2), MAX_YEARS)


@dataclass(slots=True)
class _Tally:
    name: str
    skill_id: int | None
    clues: list[Clue] = field(default_factory=list[Clue])
    pushes: dict[str, datetime] = field(default_factory=dict[str, datetime])  # repo -> push

    def detected(self) -> DetectedSkill:
        return DetectedSkill(
            name=self.name,
            skill_id=self.skill_id,
            clues=tuple(self.clues),
            level=suggested_level(len(self.pushes)),
            years=suggested_years(self.pushes.values()),
        )


def detect_skills(repos: Sequence[Repo], graph: SkillGraph) -> list[DetectedSkill]:
    """Group every clue of every repo by skill (graph, else custom), most repos first."""
    tallies: dict[str, _Tally] = {}
    for repo in repos:
        for named in _clues(repo, graph):
            skill = graph.find_by_name(named.name)
            name = skill.name if skill else named.name
            tally = tallies.setdefault(
                skill_name_key(name), _Tally(name, skill.id if skill else None)
            )
            tally.clues.append(named.clue)
            tally.pushes[repo.name] = repo.pushed_at
    ranked = sorted(tallies.values(), key=lambda tally: (-len(tally.pushes), tally.name.casefold()))
    return [tally.detected() for tally in ranked]
