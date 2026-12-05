"""Every hand-written resource link still answers; needs the internet, so opt-in."""

import httpx
import pytest

from app.domain.resources import DOC_LINKS

pytestmark = [pytest.mark.slow, pytest.mark.network]

HEADERS = {"User-Agent": "waystack-link-check"}

# MySQL's docs answer 403 to every automated client (a browser loads them): its host
# answering at all is the most this check can see.
REFUSES_SCRIPTS = {5}


def get_status(client: httpx.Client, url: str) -> int:
    """The status of `url`, asked twice when the connection fails (some hosts are flaky)."""
    try:
        return client.get(url).status_code
    except httpx.TransportError:
        return client.get(url).status_code


def test_every_resource_link_answers_2xx_or_3xx() -> None:
    refused: dict[int, str] = {}
    with httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True) as client:
        for skill_id, link in DOC_LINKS.items():
            try:
                status = get_status(client, link.url)
            except httpx.HTTPError as error:
                refused[skill_id] = type(error).__name__
                continue
            if skill_id in REFUSES_SCRIPTS and status == 403:
                continue
            if not 200 <= status < 400:
                refused[skill_id] = str(status)
    assert refused == {}
