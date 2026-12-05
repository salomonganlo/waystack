"""The `network` skip keys on the marker, never on a parametrize id that happens to match."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.conftest import pytest_collection_modifyitems


class FakeItem:
    def __init__(self, keywords: set[str], marker: bool) -> None:
        self.keywords = keywords
        self.marker = marker
        self.added: list[Any] = []

    def get_closest_marker(self, name: str) -> object | None:
        return object() if self.marker and name == "network" else None

    def add_marker(self, marker: Any) -> None:
        self.added.append(marker)


def collect(*items: FakeItem) -> None:
    config = SimpleNamespace(getoption=lambda _name: "not wip and not slow")
    pytest_collection_modifyitems(cast(pytest.Config, config), cast(list[pytest.Item], list(items)))


def test_a_network_marked_test_is_skipped() -> None:
    item = FakeItem({"network"}, marker=True)
    collect(item)
    assert len(item.added) == 1


def test_a_test_with_a_parametrize_id_network_still_runs() -> None:
    item = FakeItem({"network"}, marker=False)  # a case id, not the marker
    collect(item)
    assert item.added == []
