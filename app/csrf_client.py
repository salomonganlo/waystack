"""A test client that sends the CSRF token, for the tests and the demo seeds (D18)."""

import re
from typing import Any

import httpx2  # the HTTP client TestClient is built on
from fastapi.testclient import TestClient

from app.csrf import HEADER_NAME, SAFE_METHODS

_TOKEN_META = re.compile(r'<meta name="csrf-token" content="([^"]+)"')


class CsrfTestClient(TestClient):
    """Sends the session's token, read from the page the app renders, with every
    state-changing request: the check stays on, as in a browser. A request that sets the
    token header itself is sent as it is; `send_token = False` sends none."""

    send_token: bool = True

    def page_token(self) -> str:
        """The token of the current session, as the layout of the picker page shows it."""
        match = _TOKEN_META.search(self.get("/").text)
        if match is None:
            raise LookupError("the page carries no CSRF token")
        return match.group(1)

    def request(  # pyright: ignore[reportIncompatibleMethodOverride]
        self, method: str, url: httpx2.URL | str, **kwargs: Any
    ) -> httpx2.Response:
        headers: dict[str, str] = dict(kwargs.pop("headers", None) or {})
        if self.send_token and method.upper() not in SAFE_METHODS and HEADER_NAME not in headers:
            headers[HEADER_NAME] = self.page_token()
        return super().request(method, url, headers=headers, **kwargs)
