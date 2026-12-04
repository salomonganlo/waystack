import json
from pathlib import Path

import pytest

from app.domain.skill_graph import SkillGraph, SkillGraphError, load_skill_graph

SKILLS_FILE = Path(__file__).parents[2] / "skills.json"


@pytest.fixture
def child_first_file(tmp_path: Path) -> Path:
    """A graph file where every child is listed before its parent."""
    records = [
        {"id": 113, "name": "Next.js", "parent_id": 33},
        {"id": 33, "name": "Node.js", "parent_id": 7},
        {"id": 7, "name": "JavaScript", "parent_id": None},
        {"id": 75, "name": "Python", "parent_id": None},
    ]
    path = tmp_path / "skills.json"
    path.write_text(json.dumps(records))
    return path


def test_loads_all_100_skills_of_the_real_graph() -> None:
    graph = load_skill_graph(SKILLS_FILE)

    assert len(graph) == 100
    assert all(skill.parent_id is None or skill.parent_id in graph for skill in graph)


def test_resolves_parents_listed_after_their_children(child_first_file: Path) -> None:
    graph = load_skill_graph(child_first_file)

    assert [skill.name for skill in graph.ancestors(113)] == ["Node.js", "JavaScript"]


def test_root_skill_has_no_ancestors(child_first_file: Path) -> None:
    graph = load_skill_graph(child_first_file)

    assert graph.ancestors(75) == []


def test_lookup_by_id(child_first_file: Path) -> None:
    graph = load_skill_graph(child_first_file)

    assert graph[33].name == "Node.js"
    assert 999 not in graph
    with pytest.raises(KeyError):
        graph[999]


@pytest.mark.parametrize("name", ["Next.js", "next.js", "  NEXT.JS "])
def test_lookup_by_name_ignores_case_and_surrounding_spaces(
    child_first_file: Path, name: str
) -> None:
    graph = load_skill_graph(child_first_file)

    found = graph.find_by_name(name)

    assert found is not None
    assert found.id == 113


def test_lookup_by_unknown_name_returns_none(child_first_file: Path) -> None:
    assert load_skill_graph(child_first_file).find_by_name("Rust") is None


def test_path_label_shows_the_parent_chain_from_the_root(child_first_file: Path) -> None:
    graph = load_skill_graph(child_first_file)

    assert graph.path_label(113) == "JavaScript › Node.js › Next.js"
    assert graph.path_label(75) == "Python"


def test_real_graph_ancestors_of_next_js() -> None:
    graph = load_skill_graph(SKILLS_FILE)

    assert graph.path_label(113) == "JavaScript › Node.js › Next.js"


@pytest.mark.parametrize(
    "records",
    [
        [{"id": 1, "name": "A", "parent_id": 2}],
        [{"id": 1, "name": "A", "parent_id": 2}, {"id": 2, "name": "B", "parent_id": 1}],
        [{"id": 1, "name": "A", "parent_id": None}, {"id": 1, "name": "B", "parent_id": None}],
    ],
    ids=["missing-parent", "cycle", "duplicate-id"],
)
def test_rejects_a_broken_graph(records: list[dict[str, object]]) -> None:
    with pytest.raises(SkillGraphError):
        SkillGraph.from_records(records)
