"""The checks on what the AI and the search add to a path version, before it is stored."""

import pytest

from app.domain.enrichment import (
    MAX_RESOURCES,
    MAX_STEP_TEXT,
    MAX_TITLE,
    ChangeSummary,
    InvalidEnrichment,
    SearchFailed,
    StepText,
    WrittenText,
    found_resources,
    validated_step_text,
    validated_summary,
)
from app.domain.resources import Resource


def text(objective: str = "Objective") -> StepText:
    return StepText(objective=objective, checkpoint="Task", why_now="Now", ai_tip="Tip")


def test_step_text_is_kept_with_its_spaces_tidied() -> None:
    assert validated_step_text(text("  Build\n an API ")) == WrittenText(
        "Build an API", "Task AI help is allowed.", "Now", "Tip"
    )


@pytest.mark.parametrize("field", ["objective", "checkpoint", "why_now", "ai_tip"])
def test_step_text_with_an_empty_text_is_invalid(field: str) -> None:
    with pytest.raises(InvalidEnrichment):
        validated_step_text(text().model_copy(update={field: " \n "}))


@pytest.mark.parametrize("summary", ["", "   ", "x" * 601])
def test_an_empty_or_too_long_summary_is_invalid(summary: str) -> None:
    with pytest.raises(InvalidEnrichment):
        validated_summary(ChangeSummary(summary=summary))


def results(*pairs: tuple[object, object]) -> dict[str, object]:
    return {"results": [{"title": title, "url": url} for title, url in pairs]}


def test_found_resources_keep_titled_http_links_once_up_to_the_limit() -> None:
    response = results(
        ("Docs", "https://docs.example.com/"),
        ("Docs again", "https://docs.example.com/"),
        ("", "https://untitled.example.com/"),
        (None, "https://no-title.example.com/"),
        ("Mail", "mailto:someone@example.com"),
        ("No host", "https:///path"),
        ("Not storable\x00", "https://nul-title.example.com/"),
        ("Not storable", "https://nul.example.com/\x00"),
        ("Not storable\ud800", "https://surrogate.example.com/"),
        ("Malformed", "https://[docs.example.com/"),
        ("Tutorial", " http://tutorial.example.com/ "),
        ("Course", "https://course.example.com/"),
        ("More", "https://more.example.com/"),
    )

    assert found_resources(response) == (
        Resource("Docs", "https://docs.example.com/"),
        Resource("Tutorial", "http://tutorial.example.com/"),
        Resource("Course", "https://course.example.com/"),
    )
    assert MAX_RESOURCES == 3


def test_a_long_title_is_cut() -> None:
    (resource,) = found_resources(results(("x" * 500, "https://docs.example.com/")))

    assert len(resource.title) == MAX_TITLE


@pytest.mark.parametrize(
    "response",
    [
        None,
        "Error: ToolException('No results')",
        {"results": "not a list"},
        {"results": []},
        results(("Script", "javascript:alert(1)")),
    ],
    ids=["none", "error-text", "not-a-list", "no-results", "no-http-link"],
)
def test_a_search_without_one_usable_link_is_invalid(response: object) -> None:
    with pytest.raises(InvalidEnrichment):
        found_resources(response)


def test_a_search_that_answers_with_an_error_object_failed_and_may_be_tried_again() -> None:
    with pytest.raises(SearchFailed):
        found_resources({"error": "failed"})


def test_an_overlong_step_text_is_cut_at_a_word_and_the_other_texts_are_kept() -> None:
    long = "Build " + "a small service " * 40

    written = validated_step_text(text(long))

    objective = written.objective
    assert len(objective) <= MAX_STEP_TEXT
    assert objective.endswith("…")
    kept = objective.removesuffix("…")
    assert long.startswith(kept)
    assert long[len(kept)] == " "  # cut between two words
    assert written.checkpoint == "Task AI help is allowed."


def test_a_single_overlong_word_is_cut_hard() -> None:
    assert validated_step_text(text("x" * 1000)).objective == "x" * (MAX_STEP_TEXT - 1) + "…"


@pytest.mark.parametrize(
    "checkpoint",
    [
        "Build it. AI help is allowed",
        "Build it. AI help is allowed!",
        "Build it. ai HELP is allowed.",
        "Build it (AI help is allowed) and explain it.",
    ],
)
def test_a_checkpoint_that_already_says_ai_help_is_allowed_gets_no_second_note(
    checkpoint: str,
) -> None:
    written = validated_step_text(text().model_copy(update={"checkpoint": checkpoint}))

    assert written.checkpoint.casefold().count("ai help is allowed") == 1
