"""One header on every page (#186): home, the nav, Switch developer and the deadline chip,
through the HTTP seam (TestClient + temporary SQLite)."""

import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.csrf import FIELD_NAME, HEADER_NAME
from tests.acceptance.test_cap_path import (
    DEMAND,
    open_clinic_project,
    open_python_backend,
    rank_needs,
)
from tests.acceptance.test_cap_profile import create_developer
from tests.conftest import FakeMarketSearch, job_post_results, use_market_search


def test_home_is_the_picker_when_signed_out_and_the_profile_without_a_roadmap(
    client: TestClient,
) -> None:
    assert client.get("/").url.path == "/"
    create_developer(client)

    assert client.get("/").url.path == "/profile"


def test_home_is_the_active_roadmap_when_there_is_one(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)

    assert client.get("/").url.path == roadmap


HTMX = {"HX-Request": "true"}
SWITCH_FORM = '<form method="post" action="/developers/switch"'


def test_switch_developer_signs_out_and_shows_the_picker(client: TestClient) -> None:
    profile = create_developer(client).text
    assert SWITCH_FORM in profile

    switched = client.post("/developers/switch")

    assert switched.status_code == 200
    assert switched.url.path == "/"
    assert "Choose your profile" in switched.text
    assert SWITCH_FORM not in switched.text
    assert client.get("/profile").url.path == "/"  # signed out


def test_switch_developer_without_the_csrf_token_is_refused(client: TestClient) -> None:
    create_developer(client)

    refused = client.post("/developers/switch", headers={HEADER_NAME: "not-the-token"})

    assert refused.status_code == 403
    assert client.get("/").url.path == "/profile"  # still signed in


def test_switch_developer_then_pick_another_from_the_picker(client: TestClient) -> None:
    create_developer(client, "Maya Example", "maya@example.com")
    client.post("/developers/switch")
    create_developer(client, "Leo Example", "leo@example.com")
    picker = client.post("/developers/switch").text
    (maya,) = re.findall(
        r'action="(/developers/\d+/select)"[^>]*>\s*<input[^>]*>\s*<button[^>]*>Maya', picker
    )

    profile = client.post(maya)

    assert profile.url.path == "/profile"
    assert header_name(profile.text) == "Maya Example"


def main_nav(page: str) -> list[tuple[str, str, bool]]:
    """The header's nav items as (link, text, marked current), in order."""
    match = re.search(r'<nav aria-label="Main".*?</nav>', page, re.DOTALL)
    assert match, "no main nav on the page"
    items = re.findall(
        r'<a href="([^"]+)" data-nav="[a-z-]+"[^>]*?( aria-current="page")?>(.*?)</a>',
        match[0],
        re.DOTALL,
    )
    switch = SWITCH_FORM in match[0] and f'name="{FIELD_NAME}"' in match[0]
    return [(link, text_of(label), bool(current)) for link, current, label in items] + (
        [("/developers/switch", "Switch developer", False)] if switch else []
    )


def text_of(html: str) -> str:
    """The text of an HTML fragment, tags dropped and spaces collapsed."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def header_name(page: str) -> str:
    match = re.search(r"data-developer-name>([^<]+)<", page)
    assert match
    return match[1]


def follow_up_page(client: TestClient) -> str:
    """The follow-up questions page of a plain (no JavaScript) goal form post."""
    page = client.post("/roadmaps/questions", data={"template_id": "ai-engineer"})
    assert page.status_code == 200
    assert "A few questions" in page.text
    return page.text


def test_every_page_has_the_same_nav_with_the_current_page_marked(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    switch = ("/developers/switch", "Switch developer", False)
    my_roadmap = (roadmap, "My roadmap · Python backend")  # the goal, muted
    profile = ("/profile", "Skill profile")
    skill_map = ("/skill-map", "Skill map")  # Ada has skills

    pages = {
        "/profile": client.get("/profile").text,
        roadmap: client.get(roadmap).text,
        "version": client.get(f"{roadmap}/versions/1").text,
        "/roadmaps/new": client.get("/roadmaps/new").text,
        "follow-up": follow_up_page(client),
        "/skill-map": client.get("/skill-map").text,
    }

    def nav(current: str | None) -> list[tuple[str, str, bool]]:
        items = (my_roadmap, profile, skill_map)
        return [(link, label, link == current) for link, label in items] + [switch]

    expected = {
        "/profile": nav("/profile"),
        roadmap: nav(roadmap),
        "version": nav(None),
        "/roadmaps/new": nav(None),
        "follow-up": nav(None),
        "/skill-map": nav("/skill-map"),
    }
    assert {name: main_nav(page) for name, page in pages.items()} == expected
    assert all(header_name(page) == "Ada Example" for page in pages.values())


def test_my_roadmap_is_absent_without_a_roadmap(client: TestClient, today: date) -> None:
    create_developer(client)

    for url in ("/profile", "/roadmaps/new"):
        assert [label for _, label, _ in main_nav(client.get(url).text)] == [
            "Skill profile",
            "Switch developer",
        ], url


def test_the_picker_has_no_nav(client: TestClient) -> None:
    assert '<nav aria-label="Main"' not in client.get("/").text


def chip(page: str) -> dict[str, str] | None:
    """The header's deadline chip: its data attributes, link and text; None without one."""
    match = re.search(r"<a ([^>]*data-deadline-chip[^>]*)>(.*?)</a>", page, re.DOTALL)
    if match is None:
        return None
    attributes = dict(re.findall(r'(data-[a-z-]+|href)="([^"]*)"', match[1]))
    return {**attributes, "text": " ".join(match[2].split())}


def test_no_deadline_chip_without_a_runway(client: TestClient, today: date) -> None:
    roadmap = open_python_backend(client)

    for url in ("/profile", roadmap, "/roadmaps/new"):
        assert chip(client.get(url).text) is None, url


def test_with_a_runway_and_no_roadmap_the_chip_shows_the_runway_end(
    client: TestClient, today: date
) -> None:
    create_developer(client)

    saved = client.post("/profile/runway", data={"duration": "10 weeks"}, headers=HTMX)

    expected = {
        "href": "/profile?open=runway#runway",
        "data-date": "2027-02-15",  # 70 days from 7 Dec 2026
        "data-weeks-left": "10",
        "data-on-track": "none",
        "text": "Runway ends 15 Feb · 10 weeks left",
    }
    assert chip(saved.text) == expected  # swapped into the header at once
    for url in ("/profile", "/roadmaps/new"):
        assert chip(client.get(url).text) == expected, url


@pytest.mark.parametrize(
    ("duration", "on_track", "words"),
    [("12 months", "yes", "on track"), ("10 weeks", "no", "behind")],
)
def test_with_an_active_roadmap_the_chip_shows_its_learning_deadline_as_the_roadmap_page_does(
    client: TestClient, today: date, duration: str, on_track: str, words: str
) -> None:
    roadmap = open_python_backend(client)
    client.post("/profile/runway", data={"duration": duration})

    page = client.get(roadmap).text

    found = chip(page)
    assert found is not None
    deadline = re.search(r'data-learning-deadline="([^"]+)"', page)
    path_on_track = re.search(r'data-on-track="(yes|no)"', page[page.index('id="path"') :])
    assert deadline and path_on_track
    assert found["href"] == f"{roadmap}#learning-deadline"
    assert found["data-date"] == deadline[1]
    assert found["data-on-track"] == path_on_track[1] == on_track
    end = date.fromisoformat(deadline[1])
    weeks = (end - today).days // 7
    assert found["text"] == (
        f"Learning deadline {end.day} {end.strftime('%b')} · {weeks} week{'s' * (weeks != 1)}"
        f" left · {words}"
    )
    assert chip(client.get("/profile").text) == found  # the same chip on every page


@pytest.mark.parametrize("update", ["market", "product-needs"])
def test_a_market_or_product_needs_answer_brings_the_deadline_chip_up_to_date(
    client: TestClient, today: date, update: str
) -> None:
    if update == "market":
        roadmap = open_python_backend(client)
        use_market_search(client, FakeMarketSearch(job_post_results(26, DEMAND)))
    else:
        roadmap = open_clinic_project(client)
        rank_needs(client, "Docker")
    client.post("/profile/runway", data={"duration": "12 months"})
    before = chip(client.get(roadmap).text)
    client.post("/profile/runway", data={"duration": "10 weeks"})  # in another tab

    answer = client.post(f"{roadmap}/{update}", headers=HTMX).text

    after = chip(answer)
    assert before and before["data-on-track"] == "yes"
    assert after and after["data-on-track"] == "no"
    assert answer.count('id="site-header" hx-swap-oob="true"') == 1
    page = client.get(roadmap).text
    assert after == chip(page)
    (next_step,) = re.findall(r'data-summary-next="([^"]+)"', answer)  # the re-planned one
    assert f'data-summary-next="{next_step}"' in page


def max_widths(opening_tag: str) -> set[str]:
    """The max-width classes of an element, responsive variants included."""
    (classes,) = re.findall(r'class="([^"]*)"', opening_tag)
    return {name for name in classes.split() if name.split(":")[-1].startswith("max-w-")}


def test_the_header_and_the_page_content_share_one_width(client: TestClient) -> None:
    picker = client.get("/").text
    profile = create_developer(client).text

    for page in (picker, profile):
        header = re.search(r"<header[^>]*>\s*(<div [^>]*>)", page)
        main = re.search(r"<main [^>]*>", page)
        assert header and main
        assert max_widths(header[1]) == max_widths(main[0]) == {"max-w-4xl", "lg:max-w-5xl"}


def test_the_header_is_one_row_the_nav_then_the_chip_the_name_and_switch_developer(
    client: TestClient, today: date
) -> None:
    roadmap = open_python_backend(client)
    client.post("/profile/runway", data={"duration": "12 months"})

    for url in ("/profile", roadmap, "/skill-map"):
        page = client.get(url).text
        header = page[page.index('id="site-header"') : page.index("</header>")]
        markers = ('data-nav="roadmap"', 'data-nav="skill-map"', "data-deadline-chip")
        positions = [header.index(marker) for marker in (*markers, "data-developer-name")]
        assert positions == sorted(positions), url
        assert header.index(SWITCH_FORM) > positions[-1], url
