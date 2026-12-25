"""What the developer reads when GitHub refuses an import, or serves only part of it."""

import pytest

from app.domain.github_import import FailureCause, partial_import_notice, refused_import_notice

TOKEN_HINT = "This server has no GitHub token: setting GITHUB_TOKEN raises the hourly limit."


@pytest.mark.parametrize(
    ("cause", "message"),
    [
        (
            FailureCause.RATE_LIMIT,
            "GitHub is limiting requests from this server right now. Try again in a while,"
            " or add your skills by hand.",
        ),
        (
            FailureCause.NOT_FOUND,
            "No public GitHub user has that username. Check the spelling,"
            " or add your skills by hand.",
        ),
        (
            FailureCause.SERVER_ERROR,
            "GitHub had an error on its side. Try again later, or add your skills by hand.",
        ),
        (
            FailureCause.TIMEOUT,
            "GitHub took too long to answer. Try again, or add your skills by hand.",
        ),
        (
            FailureCause.OTHER,
            "GitHub could not be reached or gave an unexpected answer."
            " You can still add your skills by hand.",
        ),
    ],
)
def test_a_refused_import_names_its_cause(cause: FailureCause, message: str) -> None:
    assert refused_import_notice(cause, token_set=True) == message


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (FailureCause.RATE_LIMIT, "GitHub is limiting requests from this server"),
        (FailureCause.NOT_FOUND, "not found on GitHub"),
        (FailureCause.SERVER_ERROR, "GitHub had an error on its side"),
        (FailureCause.TIMEOUT, "GitHub took too long to answer"),
        (FailureCause.OTHER, "GitHub could not be reached or gave an unexpected answer"),
    ],
)
def test_a_partial_import_names_its_only_cause(cause: FailureCause, reason: str) -> None:
    assert partial_import_notice([cause, cause], repos_read=3, token_set=True) == (
        f"2 of 5 repositories could not be read, so some skills may be missing: {reason}."
    )


def test_a_partial_import_counts_each_cause_of_a_mix() -> None:
    failures = [FailureCause.TIMEOUT, FailureCause.RATE_LIMIT, FailureCause.RATE_LIMIT]

    assert partial_import_notice(failures, repos_read=1, token_set=True) == (
        "3 of 4 repositories could not be read, so some skills may be missing:"
        " GitHub is limiting requests from this server (2); GitHub took too long to answer (1)."
    )


def test_an_import_that_read_no_repository_says_so() -> None:
    assert partial_import_notice([FailureCause.SERVER_ERROR], repos_read=0, token_set=False) == (
        "No repository could be read: GitHub had an error on its side."
        " You can still add your skills by hand."
    )


def test_a_complete_import_has_no_notice() -> None:
    assert partial_import_notice([], repos_read=3, token_set=False) is None


@pytest.mark.parametrize("token_set", [True, False])
@pytest.mark.parametrize("cause", list(FailureCause))
def test_a_token_is_mentioned_only_for_a_rate_limit_without_one(
    cause: FailureCause, token_set: bool
) -> None:
    refused = refused_import_notice(cause, token_set=token_set)
    partial = partial_import_notice(
        [cause, FailureCause.TIMEOUT], repos_read=1, token_set=token_set
    )
    assert partial is not None

    expected = cause is FailureCause.RATE_LIMIT and not token_set
    for notice in (refused, partial):
        assert notice.endswith(TOKEN_HINT) is expected
        assert ("token" in notice.casefold()) is expected
