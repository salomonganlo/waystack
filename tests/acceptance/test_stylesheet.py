"""The compiled Tailwind stylesheet, through the HTTP seam."""

import re
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from app.domain.github_import import FailureCause
from app.github import GitHubError
from tests.acceptance.test_cap_profile import DEMO_REPOS, import_github
from tests.conftest import FakeGitHub

STYLESHEET_LINK = re.compile(r'<link rel="stylesheet" href="([^"]+)">')


def stylesheet_url(html: str) -> str:
    match = STYLESHEET_LINK.search(html)
    assert match, "the page links no stylesheet"
    return match.group(1)


def open_profile(client: TestClient) -> str:
    response = client.post(
        "/developers", data={"display_name": "Ada Example", "email": "ada@example.com"}
    )
    assert response.url.path == "/profile"
    return response.text


def test_the_picker_links_the_compiled_stylesheet_served_as_css(client: TestClient) -> None:
    url = stylesheet_url(client.get("/").text)

    response = client.get(url)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/css")


def test_the_profile_page_links_the_same_stylesheet(client: TestClient) -> None:
    picker_url = stylesheet_url(client.get("/").text)

    assert stylesheet_url(open_profile(client)) == picker_url


# Classes that mark elements for tests or for htmx (which styles its indicator itself).
HOOK_CLASSES = {
    "graph-skill-option",
    "detected-skill",
    "detected-skills-confirmed",
    "htmx-indicator",
}


class ClassCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.classes: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "class" and value:
                self.classes.update(value.split())


def classes_in(html: str) -> set[str]:
    collector = ClassCollector()
    collector.feed(html)
    return collector.classes - HOOK_CLASSES


def css_selector(class_name: str) -> str:
    """The class as Tailwind writes it in CSS: `sm:p-4` becomes `.sm\\:p-4`."""
    return "." + re.sub(r"([^\w-])", r"\\\1", class_name)


def rendered_pages(client: TestClient, fake_github: FakeGitHub) -> dict[str, str]:
    """The picker, its error state, the profile page, the partial states and the roadmap."""
    htmx = {"HX-Request": "true"}
    pages = {
        "picker": client.get("/").text,
        "picker error": client.post(
            "/developers", data={"display_name": "Ada Example", "email": "not-an-email"}
        ).text,
        "profile": open_profile(client),
    }
    pages["skill list"] = client.post(
        "/profile/custom-skills",
        data={"name": "Rust", "level": "Beginner", "years": "1"},
        headers=htmx,
    ).text
    pages["skill list error"] = client.post(
        "/profile/custom-skills",
        data={"name": "Elixir", "level": "Beginner", "years": "99"},
        headers=htmx,
    ).text
    pages["skill options"] = client.get(
        "/profile/skill-options", params={"q": "node"}, headers=htmx
    ).text
    fake_github.repos = DEMO_REPOS
    fake_github.failures = (FailureCause.TIMEOUT,)
    pages["detected skills"] = import_github(client).text
    pages["detected skills added"] = client.post(
        "/profile/github-import/confirm-selected",
        data={"key": "custom:Rust", "level": "Beginner", "years": "1", "selected": "custom:Rust"},
        headers=htmx,
    ).text
    pages["import refused"] = import_github(client, "-bad-").text
    fake_github.error = GitHubError(FailureCause.RATE_LIMIT)
    pages["import failed"] = import_github(client).text
    client.post(
        "/profile/skills", data={"skill_id": "75", "level": "Advanced", "years": "3"}, headers=htmx
    )
    pages["roadmap"] = client.post("/roadmaps", data={"template_id": "python-backend"}).text
    pages["profile with roadmap"] = client.get("/profile").text
    return pages


def test_pages_and_partials_are_styled_by_the_compiled_stylesheet(
    client: TestClient, fake_github: FakeGitHub
) -> None:
    pages = rendered_pages(client, fake_github)
    stylesheet = client.get(stylesheet_url(pages["picker"])).text

    used = {name: classes_in(html) for name, html in pages.items()}
    unstyled = {
        name: sorted(c for c in classes if css_selector(c) not in stylesheet)
        for name, classes in used.items()
    }

    assert all(used[name] for name in pages if name != "skill options"), "a page has no classes"
    assert {name: missing for name, missing in unstyled.items() if missing} == {}
