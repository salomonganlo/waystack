"""Which target company an ATS post belongs to (#170)."""

import pytest

from app.domain.target_companies import BOARD_ERROR, checked_board, match_length


@pytest.mark.parametrize(
    ("board", "key", "length"),
    [
        ("carelink", "carelink", 8),  # the same key
        ("carelink", "carelinkhealth", 8),  # the board starts the typed name
        ("carelinkhealth", "carelink", 8),  # the typed name starts the board
        ("ox", "ox", 2),  # a short key still counts when whole
        ("care", "carelink", 4),  # four characters are enough
        ("car", "carelink", 0),  # three are not
        ("medly", "carelink", 0),
        ("linkcare", "carelink", 0),  # not a prefix
    ],
)
def test_a_board_matches_a_company_by_the_same_key_or_a_prefix_of_four_characters(
    board: str, key: str, length: int
) -> None:
    assert match_length(board, key) == length


def test_a_malformed_board_address_is_refused_in_our_own_words() -> None:
    with pytest.raises(ValueError, match="Enter a job-board address") as refused:
        checked_board("https://[boards.greenhouse.io/carelink")
    assert str(refused.value) == BOARD_ERROR
