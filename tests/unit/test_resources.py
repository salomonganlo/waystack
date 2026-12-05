"""Fallback resources: a doc link per graph skill, a search link per custom skill."""

from urllib.parse import parse_qs, urlsplit

from app.domain.gap import CustomSkillRef
from app.domain.resources import DOC_LINKS, fallback_resources
from app.domain.skill_graph import load_skill_graph
from tests.conftest import isolated_settings

GRAPH = load_skill_graph(isolated_settings().skill_graph_path)


# Graph ids whose link is a tutorial, article or community guide, not the tool's own docs.
NOT_OFFICIAL = {
    7,  # JavaScript: MDN, which does not own the language
    21,  # HTML: MDN
    22,  # CSS: MDN
    60,  # Project Management: Atlassian guide
    71,  # Microservices: microservices.io
    78,  # Design: Material Design
    90,  # C++: cppreference, a community wiki
    92,  # SQL: sqltutorial.org
    177,  # DevOps: roadmap.sh
    179,  # Data Engineering: Databricks blog
    221,  # API: MDN Web APIs, one vendor's view of a general concept
    231,  # Agile: the manifesto
    315,  # Data Analytics: a training path
    377,  # REST API: MDN glossary
    385,  # Machine Learning: scikit-learn's user guide
    386,  # QA: ISTQB certification page
    388,  # Mobile: web.dev PWA course
    414,  # Automation Testing: Fowler's article
    505,  # NoSQL: an explainer
    559,  # Prompt Engineering: Anthropic's guide
    1203,  # JWT: jwt.io
    1319,  # RAG: LangChain's tutorial
    1336,  # AI: a crash course
    1574,  # AI Engineering: a blog post
}


def test_every_graph_skill_has_a_link_labelled_by_its_source() -> None:
    for skill in GRAPH:
        (resource,) = fallback_resources(skill.id, skill.name)
        assert urlsplit(resource.url).scheme == "https", skill.name
        label = "guide" if skill.id in NOT_OFFICIAL else "official documentation"
        assert resource.title == f"{skill.name} {label}"


def test_exactly_the_reviewed_entries_are_not_official() -> None:
    assert {skill_id for skill_id, link in DOC_LINKS.items() if not link.official} == NOT_OFFICIAL


def test_tableau_links_to_a_page_that_exists() -> None:
    assert DOC_LINKS[454].url == (
        "https://help.tableau.com/current/guides/get-started-tutorial/en-us/"
        "get-started-tutorial-home.htm"
    )


def test_moved_langchain_and_anthropic_docs_use_their_final_location() -> None:
    assert {skill_id: DOC_LINKS[skill_id].url for skill_id in (559, 612, 1319, 1628)} == {
        559: "https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/overview",
        612: "https://docs.langchain.com/oss/python/langchain/overview",
        1319: "https://docs.langchain.com/oss/python/deepagents/rag",
        1628: "https://code.claude.com/docs/en/overview",
    }


def test_the_docs_table_lists_only_graph_skills_and_no_link_twice() -> None:
    assert set(DOC_LINKS) == {skill.id for skill in GRAPH}
    urls = [link.url for link in DOC_LINKS.values()]
    assert len(set(urls)) == len(urls)


def test_a_custom_skill_gets_a_search_link_for_its_documentation() -> None:
    (resource,) = fallback_resources(CustomSkillRef(7), "Rust & Wasm")

    url = urlsplit(resource.url)
    assert url.scheme == "https"
    assert parse_qs(url.query)["q"] == ["Rust & Wasm official documentation"]
    assert resource.title == "Search: Rust & Wasm documentation"
