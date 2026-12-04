"""Fallback resources: an official-docs link per graph skill, a search link per custom skill."""

from urllib.parse import parse_qs, urlsplit

from app.domain.gap import CustomSkillRef
from app.domain.resources import OFFICIAL_DOCS, fallback_resources
from app.domain.skill_graph import load_skill_graph
from tests.conftest import isolated_settings

GRAPH = load_skill_graph(isolated_settings().skill_graph_path)


def test_every_graph_skill_has_an_official_docs_link() -> None:
    for skill in GRAPH:
        (resource,) = fallback_resources(skill.id, skill.name)
        assert urlsplit(resource.url).scheme == "https", skill.name
        assert resource.title == f"{skill.name} official documentation"


def test_the_docs_table_lists_only_graph_skills_and_no_link_twice() -> None:
    assert set(OFFICIAL_DOCS) == {skill.id for skill in GRAPH}
    assert len(set(OFFICIAL_DOCS.values())) == len(OFFICIAL_DOCS)


def test_a_custom_skill_gets_a_search_link_for_its_documentation() -> None:
    (resource,) = fallback_resources(CustomSkillRef(7), "Rust & Wasm")

    url = urlsplit(resource.url)
    assert url.scheme == "https"
    assert parse_qs(url.query)["q"] == ["Rust & Wasm official documentation"]
    assert resource.title == "Search: Rust & Wasm documentation"
