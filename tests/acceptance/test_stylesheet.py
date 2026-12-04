"""The compiled Tailwind stylesheet, through the HTTP seam."""

import re

from fastapi.testclient import TestClient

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
