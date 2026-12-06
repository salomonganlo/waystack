"""htmx is served by the app itself: no third-party script runs, and the demo works offline."""

import hashlib
import re
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT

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
