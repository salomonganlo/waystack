"""Mapping public GitHub clues to detected skills: a pure function over the real skill graph."""

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from app.domain.github_import import DetectedSkill, Repo, detect_skills, is_github_username
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph, load_skill_graph
from tests.unit.test_skill_graph import SKILLS_FILE

PYTHON, DOCKER, GITHUB_ACTIONS = 75, 13, 1183


@pytest.fixture(scope="module")
def graph() -> SkillGraph:
    return load_skill_graph(SKILLS_FILE)


def repo(
    name: str = "demo-api",
    *,
    pushed: str = "2025-06-01",
    languages: Mapping[str, int] | None = None,
    topics: tuple[str, ...] = (),
    files: Mapping[str, str] | None = None,
) -> Repo:
    return Repo(
        name=name,
        pushed_at=datetime.fromisoformat(pushed).replace(tzinfo=UTC),
        languages=languages or {},
        topics=topics,
        files=files or {},
    )


def by_name(detected: list[DetectedSkill]) -> dict[str, DetectedSkill]:
    return {skill.name: skill for skill in detected}


def test_a_repo_language_becomes_the_graph_skill_with_its_byte_share(graph: SkillGraph) -> None:
    detected = detect_skills([repo(languages={"Python": 6_000, "HTML": 4_000})], graph)

    python = by_name(detected)["Python"]
    assert python.skill_id == PYTHON
    assert [str(clue) for clue in python.clues] == ["demo-api: language, Python, 60% of bytes"]


def test_a_language_outside_the_skill_graph_becomes_a_custom_skill(graph: SkillGraph) -> None:
    detected = by_name(detect_skills([repo(languages={"Rust": 9_000, "Makefile": 1_000})], graph))

    assert detected["Rust"].skill_id is None
    assert "Makefile" not in detected  # build tooling, not a skill


def python_repos(pushed: list[str]) -> list[Repo]:
    return [
        repo(f"repo-{i}", pushed=day, languages={"Python": 100}) for i, day in enumerate(pushed)
    ]


@pytest.mark.parametrize(
    ("pushed", "level", "years"),
    [
        (["2025-06-01"], Level.BEGINNER, 0),
        (["2024-06-01", "2025-06-01"], Level.INTERMEDIATE, 1),
        (["2023-01-01", "2024-01-01", "2025-01-01", "2025-05-01"], Level.INTERMEDIATE, 2),
        (
            ["2021-01-01", "2022-01-01", "2023-01-01", "2024-01-01", "2025-01-01"],
            Level.ADVANCED,
            4,
        ),
        ([f"20{y}-01-01" for y in range(10, 26)], Level.ADVANCED, 15),  # never Expert
    ],
    ids=["1-repo", "2-repos", "4-repos", "5-repos", "16-repos"],
)
def test_level_follows_the_repo_count_and_years_the_push_span(
    graph: SkillGraph, pushed: list[str], level: Level, years: int
) -> None:
    python = by_name(detect_skills(python_repos(pushed), graph))["Python"]

    assert python.level == level
    assert python.years == years
    assert len(python.clues) == len(pushed)


@pytest.mark.parametrize(
    ("first", "last", "years"),
    [
        ("2024-01-01", "2024-02-01", 0),
        ("2024-01-01", "2024-07-01", 1),
        ("2024-01-01", "2025-07-01", 1),
        ("2024-01-01", "2026-06-01", 2),
        ("1900-01-01", "2025-01-01", 50),
    ],
    ids=["1-month", "6-months", "1.5-years", "2.4-years", "above-the-cap"],
)
def test_years_are_whole_numbers_from_the_push_span(
    graph: SkillGraph, first: str, last: str, years: int
) -> None:
    detected = by_name(detect_skills(python_repos([first, last]), graph))["Python"]

    assert detected.years == years
    assert isinstance(detected.years, int)


PYPROJECT = """
[project]
name = "demo"
dependencies = ["fastapi[standard]>=0.110", "sqlmodel"]

[dependency-groups]
dev = ["pytest"]
"""
PACKAGE_JSON = (
    '{"dependencies": {"next": "15.0.0", "react": "^19"}, "devDependencies": {"jest": "29"}}'
)


@pytest.mark.parametrize(
    ("path", "content", "package", "skill"),
    [
        ("pyproject.toml", PYPROJECT, "fastapi", "FastAPI"),
        ("requirements.txt", "# web\nDjango==5.1\n-r base.txt\n", "django", "Django"),
        ("package.json", PACKAGE_JSON, "react", "React.js"),
        ("package.json", PACKAGE_JSON, "next", "Next.js"),
        ("package.json", '{"dependencies": {"express": "^4"}}', "express", "Express.js"),
        ("package.json", PACKAGE_JSON, "jest", "Jest"),
        (
            "composer.json",
            '{"require": {"laravel/framework": "^11"}}',
            "laravel/framework",
            "Laravel",
        ),
        (
            "pom.xml",
            "<artifactId>spring-boot-starter-web</artifactId>",
            "spring-boot",
            "Spring Boot",
        ),
    ],
    ids=["fastapi", "django", "react", "next", "express", "jest", "laravel", "spring-boot"],
)
def test_a_manifest_dependency_becomes_the_graph_skill(
    graph: SkillGraph, path: str, content: str, package: str, skill: str
) -> None:
    detected = by_name(detect_skills([repo(files={path: content})], graph))[skill]

    assert detected.skill_id is not None
    assert graph[detected.skill_id].name == skill
    clues = [str(item) for item in detected.clues]
    assert clues == [f"demo-api: dependency, {path} depends on {package}"]


@pytest.mark.parametrize(
    ("path", "skill_id", "detail"),
    [
        ("Dockerfile", DOCKER, "Dockerfile"),
        ("docker-compose.yml", DOCKER, "docker-compose.yml"),
        (".github/workflows/ci.yml", GITHUB_ACTIONS, "workflow .github/workflows/ci.yml"),
    ],
    ids=["dockerfile", "compose", "workflow"],
)
def test_a_tooling_file_becomes_its_graph_skill(
    graph: SkillGraph, path: str, skill_id: int, detail: str
) -> None:
    (detected,) = detect_skills([repo(files={path: ""})], graph)

    assert detected.skill_id == skill_id
    assert [str(item) for item in detected.clues] == [f"demo-api: file, {detail}"]


def test_a_manifest_shows_its_language_even_outside_the_graph(graph: SkillGraph) -> None:
    detected = by_name(detect_skills([repo(files={"Cargo.toml": "", "go.mod": ""})], graph))

    assert detected["Rust"].skill_id is None
    assert detected["Golang"].skill_id is not None
    assert [str(item) for item in detected["Rust"].clues] == ["demo-api: file, Cargo.toml"]


def test_topics_matching_graph_skills_are_clues_and_others_are_ignored(
    graph: SkillGraph,
) -> None:
    topics = ("nextjs", "react", "machine-learning", "hackathon")

    detected = by_name(detect_skills([repo(topics=topics)], graph))

    assert sorted(detected) == ["Machine Learning", "Next.js", "React.js"]
    assert [str(item) for item in detected["Next.js"].clues] == ["demo-api: topic, nextjs"]


def test_several_signals_from_one_repo_count_as_one_repo(graph: SkillGraph) -> None:
    files = {"pyproject.toml": PYPROJECT}

    python = by_name(detect_skills([repo(languages={"Python": 1}, files=files)], graph))["Python"]

    assert len(python.clues) == 2
    assert python.level == Level.BEGINNER


@pytest.mark.parametrize(
    ("language", "skill"),
    [("Go", "Golang"), ("Shell", "Bash"), ("Vue", "Vue.js"), ("SCSS", "CSS"), ("HCL", "Terraform")],
)
def test_github_language_names_are_mapped_to_their_graph_skill(
    graph: SkillGraph, language: str, skill: str
) -> None:
    (detected,) = detect_skills([repo(languages={language: 100})], graph)

    assert detected.skill_id is not None
    assert graph[detected.skill_id].name == skill


def test_detected_skills_come_most_repos_first_then_by_name(graph: SkillGraph) -> None:
    repos = [
        repo("a", languages={"Python": 1, "TypeScript": 1}),
        repo("b", languages={"TypeScript": 1, "CSS": 1}),
    ]

    assert [skill.name for skill in detect_skills(repos, graph)] == ["TypeScript", "CSS", "Python"]


@pytest.mark.parametrize("username", ["octocat", "a", "dev-example-42", "A" * 39])
def test_valid_github_usernames(username: str) -> None:
    assert is_github_username(username)


@pytest.mark.parametrize(
    "username",
    [
        "",
        "-dev",
        "dev-",
        "dev--example",
        "dev_example",
        "a" * 40,
        "a-" * 19 + "ab",
        "../users",
        "a b",
    ],
)
def test_invalid_github_usernames(username: str) -> None:
    assert not is_github_username(username)


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("pyproject.toml", "[project"),
        ("package.json", "{not json"),
        ("package.json", "[]"),
        ("package.json", '{"dependencies": 1}'),
        ("composer.json", '{"require": [{}]}'),
        ("package.json", '{"dependencies":' * 100_000),
        ("composer.json", "[" * 100_000),
        ("pyproject.toml", "a = " + "[" * 100_000),
        ("pyproject.toml", "a" + ".a" * 100_000 + " = 1"),
        ("package.json", '{"dependencies": ' + "9" * 5000 + "}"),
        ("pyproject.toml", "a = " + "9" * 5000),
        ("pyproject.toml", "project = 1"),
        ("pyproject.toml", "[project]\ndependencies = [1]"),
        ("pyproject.toml", "[tool.poetry.group]\ndev = 1"),
    ],
    ids=[
        "bad-toml",
        "bad-json",
        "json-list",
        "json-number",
        "json-list-of-objects",
        "deep-json",
        "deep-json-list",
        "deep-toml",
        "deep-toml-key",
        "long-json-number",
        "long-toml-number",
        "toml-number",
        "toml-requirement-number",
        "toml-group-number",
    ],
)
def test_a_malformed_manifest_only_counts_as_present(
    graph: SkillGraph, path: str, content: str
) -> None:
    detected = detect_skills([repo(files={path: content})], graph)

    assert [str(item) for skill in detected for item in skill.clues] == [f"demo-api: file, {path}"]


def test_custom_skill_names_differing_in_case_or_spacing_are_one_skill(
    graph: SkillGraph,
) -> None:
    repos = [repo("a", languages={"Gleam": 1}), repo("b", languages={" GLEAM  ": 1})]

    (detected,) = detect_skills(repos, graph)

    assert detected.name == "Gleam"
    assert [clue.repo for clue in detected.clues] == ["a", "b"]
