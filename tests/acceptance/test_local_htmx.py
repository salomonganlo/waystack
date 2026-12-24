"""htmx is served by the app itself: no third-party script runs, and the demo works offline."""

import hashlib
import re
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import cast
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT
from app.web import get_today
from tests.acceptance.test_cap_path import add_company
from tests.acceptance.test_cap_profile import HTMX, VOID_TAGS
from tests.acceptance.test_stylesheet import rendered_pages
from tests.conftest import FakeGitHub

SCRIPT_SRC = re.compile(r'<script[^>]*\bsrc="([^"]+)"')
# sha256 of dist/htmx.min.js of htmx.org 2.0.4, identical on jsDelivr and unpkg.
HTMX_2_0_4_SHA256 = "e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447"


def test_the_layout_loads_scripts_from_its_own_origin_only(client: TestClient) -> None:
    sources = SCRIPT_SRC.findall(client.get("/").text)

    assert sources, "the layout loads no script"
    assert [src for src in sources if urlsplit(src).netloc not in {"", "testserver"}] == []


def test_the_layout_loads_htmx_from_static(client: TestClient) -> None:
    sources = SCRIPT_SRC.findall(client.get("/").text)
    htmx = [src for src in sources if src.endswith("/static/js/htmx.min.js")]

    assert htmx
    response = client.get(htmx[0])
    assert response.status_code == 200
    assert hashlib.sha256(response.content).hexdigest() == HTMX_2_0_4_SHA256


def test_no_template_names_another_origin_in_a_script_tag() -> None:
    templates = (PROJECT_ROOT / "app" / "templates").rglob("*.html")
    remote = [
        path.name
        for path in templates
        if re.search(r'<script[^>]*\bsrc="(?:https?:)?//', path.read_text(encoding="utf-8"))
    ]

    assert remote == []


# --- A request inside an htmx form keeps its own swap (#202) ------------------------------------


REQUEST_ATTRIBUTES = {"hx-get", "hx-post", "hx-put", "hx-patch", "hx-delete"}


class SwapInheritance(HTMLParser):
    """Collects the opening tags that send their own request and would take their `hx-swap`
    from an ancestor form that sends its own request and swaps `outerHTML`: htmx inherits it
    from the nearest ancestor that sets one, unless that ancestor's `hx-disinherit` names it
    (or is `*`). A form that sends nothing itself sets the swap its buttons share on purpose."""

    def __init__(self) -> None:
        super().__init__()
        self.open: list[tuple[str, dict[str, str | None]]] = []
        self.inheriting: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if REQUEST_ATTRIBUTES & found.keys() and "hx-swap" not in found:
            source = next(((t, a) for t, a in reversed(self.open) if "hx-swap" in a), None)
            tag_name, form = source or ("", {})
            if (
                tag_name == "form"
                and REQUEST_ATTRIBUTES & form.keys()
                and form["hx-swap"] == "outerHTML"
            ):
                disinherited = (form.get("hx-disinherit") or "").split()
                if not {"*", "hx-swap"} & set(disinherited):
                    self.inheriting.append(self.get_starttag_text() or tag)
        if tag not in VOID_TAGS:
            self.open.append((tag, found))

    def handle_endtag(self, tag: str) -> None:
        if tag not in VOID_TAGS and self.open:
            self.open.pop()


def inherited_outer_swaps(page: str) -> list[str]:
    """The opening tags of `page` that send their own request without an `hx-swap`, inside a
    form whose `hx-swap="outerHTML"` they would inherit (#185)."""
    parser = SwapInheritance()
    parser.feed(page)
    return parser.inheriting


def test_a_request_inside_an_outer_html_form_without_its_own_swap_is_caught() -> None:
    page = (
        '<form hx-post="/a" hx-target="#a" hx-swap="outerHTML"><div>'
        '<input name="q" hx-get="/search" hx-target="#options">'
        '<input name="r" hx-get="/other" hx-swap="innerHTML">'
        "</div></form>"
        '<form hx-post="/b" hx-swap="outerHTML" hx-disinherit="hx-swap hx-target">'
        '<input name="s" hx-get="/search">'
        "</form>"
        '<form hx-post="/c" hx-swap="outerHTML" hx-disinherit="*"><input hx-get="/d"></form>'
        '<div hx-swap="outerHTML"><button hx-post="/e">Go</button></div>'
        # A form that sends nothing itself sets the swap its buttons share (the goal panel).
        '<form hx-target="#f" hx-swap="outerHTML"><button hx-post="/f">Go</button></form>'
    )

    assert inherited_outer_swaps(page) == ['<input name="q" hx-get="/search" hx-target="#options">']


# Every template's htmx form that swaps `outerHTML`, by a marker of its rendered opening tag.
OUTER_HTML_FORMS = {
    "profile.html (GitHub import)": 'hx-post="/profile/github-import"',
    "profile.html (graph skill)": 'hx-post="/profile/skills"',
    "profile.html (custom skill)": 'hx-post="/profile/custom-skills"',
    "detected_skills.html": "data-detected-form",
    "skill_list.html": 'hx-put="/profile/skills/',
    "goal_panel.html": 'action="/roadmaps/questions" hx-target="#goal-panel"',
    "follow_up_form.html": 'hx-target="#goal-panel" hx-swap="outerHTML" hx-sync=',
    "domain_list.html (add)": 'hx-post="/profile/domains"',
    "domain_list.html (edit)": 'id="edit-domain-',
    "domain_list.html (delete)": '/delete" hx-target="#domain-experience"',
    "runway.html (set)": 'hx-post="/profile/runway"',
    "runway.html (clear)": 'hx-post="/profile/runway/clear"',
    "_ui.html (runway check)": 'hx-post="/profile/runway/confirm"',
    "model_picker.html": 'hx-post="/profile/preferred-model"',
    "target_domain.html": 'hx-target="#target-domain" hx-swap="outerHTML" class=',
    "target_companies.html": "data-domain-suggestion=",
}


def test_every_outer_html_form_of_the_templates_is_listed() -> None:
    forms = [
        f"{template.name}: {form}"
        for template in sorted((PROJECT_ROOT / "app" / "templates").rglob("*.html"))
        for form in re.findall(r'<form\b[^>]*hx-swap="outerHTML"', template.read_text())
    ]

    assert len(forms) == len(OUTER_HTML_FORMS), forms


def test_no_request_in_a_rendered_page_inherits_a_form_s_outer_html_swap(
    client: TestClient, fake_github: FakeGitHub, today: date
) -> None:
    pages = rendered_pages(client, fake_github)
    pages["domains"] = client.post(
        "/profile/domains", data={"domain": "fintech", "years": "2"}, headers=HTMX
    ).text
    pages["runway"] = client.post(
        "/profile/runway", data={"duration": "6 months"}, headers=HTMX
    ).text
    pages["profile with settings"] = client.get("/profile").text
    goal = {"goal_text": "A booking API", "goal_type": "project", "hours_per_week": "6"}
    pages["follow-up form"] = client.post("/roadmaps/questions", data=goal, headers=HTMX).text
    pages["follow-up page"] = client.post("/roadmaps/questions", data=goal).text
    roadmap = client.post("/roadmaps", data={"template_id": "react-frontend"}).url.path
    for name in ("CareLink", "Pulsewise"):
        add_company(client, roadmap, name, "healthtech")
    pages["roadmap with target companies"] = client.get(roadmap).text
    later = today + timedelta(days=31)  # the runway set above is old: the page asks about it
    cast(FastAPI, client.app).dependency_overrides[get_today] = lambda: later
    pages["profile with an old runway"] = client.get("/profile").text

    rendered = "\n".join(pages.values())
    assert [form for form, marker in OUTER_HTML_FORMS.items() if marker not in rendered] == []
    assert 'hx-get="/profile/skill-options"' in pages["profile"]  # the #185 search input
    inheriting = {name: inherited_outer_swaps(page) for name, page in pages.items()}
    assert {name: tags for name, tags in inheriting.items() if tags} == {}
