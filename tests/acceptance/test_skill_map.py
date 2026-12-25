"""The skill map (#190): the skill graph coloured by where the developer stands, through
the HTTP seam (TestClient + temporary SQLite)."""

import re
from collections import Counter
from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.skill_graph import load_skill_graph
from tests.acceptance.test_cap_gap import rows
from tests.acceptance.test_cap_path import GIT, PYTHON, open_python_backend
from tests.acceptance.test_cap_profile import add_custom_skill, create_developer
from tests.acceptance.test_cap_progress import complete
from tests.acceptance.test_site_header import main_nav

GRAPH = load_skill_graph(Path("skills.json"))
ROOTS = {skill.id for skill in GRAPH if skill.parent_id is None}


def counts(page: str) -> dict[str, str]:
    match = re.search(r"<p ([^>]*data-counts[^>]*)>", page)
    assert match, "no counts on the page"
    return dict(re.findall(r'data-([a-z-]+)="([^"]*)"', match[1]))


def test_the_map_renders_every_root_once_with_counts_that_match_the_profile_and_gap(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)  # Python, SQL, Git, Rust; Git is levelled up
    pending = [
        step
        for step in rows(client.get(roadmap).text, "data-step").values()
        if step["status"] == "pending"
    ]

    page = client.get("/skill-map")

    assert page.status_code == 200
    roots = Counter(int(root) for root in re.findall(r'data-root="(\d+)"', page.text))
    assert set(roots) == ROOTS
    assert set(roots.values()) == {1}
    assert counts(page.text) == {
        "known": "3",  # Python, SQL and Rust; Git is to learn
        "to-learn": str(len(pending)),
        "done": "0",
    }
    assert len(pending) == 7


def test_a_to_learn_skill_links_to_its_step_on_the_roadmap(client: TestClient) -> None:
    roadmap = open_python_backend(client)
    page = client.get(roadmap).text
    step = rows(page, "data-step")[GIT]
    heading = re.search(rf'<h4 id="step-{step["position"]}"[^>]*>\s*{step["position"]}\. Git', page)
    assert heading, "the step has no anchor"

    git = re.search(
        rf'<span data-map-skill data-skill-id="{GIT}".*?(?=<span data-map-skill|</ul>)',
        client.get("/skill-map").text,
        re.DOTALL,
    )

    assert git
    assert 'data-state="to learn"' in git[0]
    assert f'href="{roadmap}#step-{step["position"]}"' in git[0]


def roots_in(html: str) -> set[int]:
    return {int(root) for root in re.findall(r'data-root="(\d+)"', html)}


def test_a_done_step_shows_done_custom_skills_sit_outside_the_graph_and_untouched_trees_fold(
    client: TestClient,
) -> None:
    roadmap = open_python_backend(client)
    complete(client, client.get(roadmap).text, 1)  # Git: Beginner → Intermediate

    page = client.get("/skill-map").text

    skills = rows(page, "data-map-skill")
    assert skills[GIT] == {"state": "done", "level": "Intermediate", "target": "Intermediate"}
    assert skills[PYTHON] == {"state": "known", "level": "Advanced", "target": "none"}
    assert skills["Rust"] == {"state": "known", "level": "Expert", "target": "none"}
    outside = page[page.index("data-outside-graph") :]
    assert 'data-custom-skill="Rust"' in outside[: outside.index("</section>")]
    assert counts(page) == {"known": "3", "to-learn": "6", "done": "1"}
    shown, folded = page.split("<details data-rest")
    assert {GIT, PYTHON} <= roots_in(shown)
    assert roots_in(folded) == ROOTS - roots_in(shown)


def test_without_skills_the_map_prompts_to_add_some_and_the_header_has_no_link(
    client: TestClient,
) -> None:
    profile = create_developer(client).text
    assert "/skill-map" not in profile

    page = client.get("/skill-map").text

    assert "data-map-empty" in page
    assert 'href="/profile"' in page[page.index("data-map-empty") :]
    assert counts(page) == {"known": "0", "to-learn": "0", "done": "0"}
    assert roots_in(page) == ROOTS  # all folded into the rest of the graph


def test_the_header_links_the_map_once_the_developer_has_a_skill(client: TestClient) -> None:
    create_developer(client)
    add_custom_skill(client, "Rust", "Expert", "3")

    assert ("/skill-map", "Skill map", False) in main_nav(client.get("/profile").text)
    assert ("/skill-map", "Skill map", True) in main_nav(client.get("/skill-map").text)


def test_every_page_loads_the_script_that_opens_a_linked_folded_step(client: TestClient) -> None:
    """The opening itself is checked live; the `step-N` ids in the folded steps' summaries
    are in `test_a_folded_step_keeps_its_skill_map_anchor_in_its_summary_line` (#219)."""
    page = client.get(open_python_backend(client)).text

    linked = re.search(r'<script src="([^"]*/static/js/linked-step\.js)" defer></script>', page)
    assert linked
    script = client.get(linked[1])

    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    for moment in ("htmx.onLoad", '"hashchange"'):
        assert moment in script.text
