"""The app answers only to its own addresses, so another site's name pointed at this machine
(DNS rebinding) reaches neither the website nor its data."""

import pytest

from tests.conftest import CsrfTestClient


@pytest.mark.parametrize(
    "host", ["localhost", "localhost:8000", "127.0.0.1:8000", "127.0.0.1:8001", "[::1]:8000"]
)
def test_local_mode_answers_on_this_machines_own_names(client: CsrfTestClient, host: str) -> None:
    assert client.get("/api/v1/session", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    ["attacker.example.com", "localhost.example.com", "192.168.1.20:8000", "testserver", ""],
)
@pytest.mark.parametrize("path", ["/", "/openapi.json", "/assets/a.js", "/api/v1/session"])
def test_local_mode_refuses_any_other_name(client: CsrfTestClient, host: str, path: str) -> None:
    response = client.get(path, headers={"host": host})

    assert response.status_code == 400
    assert "set-cookie" not in response.headers


def test_a_write_under_another_name_is_refused(client: CsrfTestClient) -> None:
    response = client.post(
        "/api/v1/developers",
        json={"display_name": "Ada Example", "email": "ada@example.com"},
        headers={"host": "attacker.example.com"},
    )

    assert response.status_code == 400
    assert client.get("/api/v1/developers").json() == []
