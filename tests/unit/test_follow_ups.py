"""Follow-up questions: the LLM's questions checked before they reach the form, and the
answers turned into context for later LLM calls. Pure functions, no LLM."""

from collections.abc import Callable, Sequence

import pytest

from app.agent.follow_ups import follow_up_input
from app.agent.path_enrichment import PathBrief, StepBrief, step_text_input
from app.domain.follow_ups import (
    MAX_QUESTION_LENGTH,
    FollowUp,
    FollowUpAnswer,
    FollowUpQuestions,
    InvalidFollowUps,
    QuestionKind,
    SuggestedQuestion,
    answered,
    answers_context,
    validated_questions,
)
from app.domain.profile import GoalType, LearningFormat, Level, RatedSkill

CHOICE, TEXT = QuestionKind.SINGLE_CHOICE, QuestionKind.SHORT_TEXT


def ask(*questions: SuggestedQuestion) -> FollowUpQuestions:
    return FollowUpQuestions(questions=list(questions))


def choice(text: str, *options: str) -> SuggestedQuestion:
    return SuggestedQuestion(text=text, kind=CHOICE, options=list(options))


def short(text: str) -> SuggestedQuestion:
    return SuggestedQuestion(text=text, kind=TEXT)


def test_valid_questions_are_kept_in_order() -> None:
    answer = ask(
        choice("Which kind of chatbot?", "Q&A over your docs", "An agent with tools"),
        short("Which docs will it answer from?"),
    )

    assert validated_questions(answer) == (
        FollowUp("Which kind of chatbot?", CHOICE, ("Q&A over your docs", "An agent with tools")),
        FollowUp("Which docs will it answer from?", TEXT),
    )


def test_questions_past_the_third_are_dropped() -> None:
    answer = ask(*(short(f"Question {n}?") for n in range(1, 6)))

    assert [q.text for q in validated_questions(answer)] == [
        "Question 1?",
        "Question 2?",
        "Question 3?",
    ]


def test_a_question_of_exactly_the_maximum_length_is_kept() -> None:
    text = "?" * MAX_QUESTION_LENGTH

    assert validated_questions(ask(short(text))) == (FollowUp(text, TEXT),)


INVALID = {
    "question too long": short("?" * (MAX_QUESTION_LENGTH + 1)),
    "empty question": short("   "),
    "one option": choice("Which one?", "Only this"),
    "six options": choice("Which one?", "a", "b", "c", "d", "e", "f"),
    "a blank option": choice("Which one?", "a", " "),
    "option too long": choice("Which one?", "a", "b" * (MAX_QUESTION_LENGTH + 1)),
}


@pytest.mark.parametrize("question", INVALID.values(), ids=INVALID.keys())
def test_an_invalid_question_makes_the_whole_answer_a_failure(
    question: SuggestedQuestion,
) -> None:
    with pytest.raises(InvalidFollowUps):
        validated_questions(ask(short("Which docs?"), question))


def test_short_text_questions_drop_any_options_and_spaces_are_tidied() -> None:
    answer = ask(
        SuggestedQuestion(text="  Which   docs? ", kind=TEXT, options=["ignored"]),
        choice("Which kind?", " Q&A ", "Agent"),
    )

    assert validated_questions(answer) == (
        FollowUp("Which docs?", TEXT),
        FollowUp("Which kind?", CHOICE, ("Q&A", "Agent")),
    )


FIXED_TOPICS = [
    "How many hours per week can you spend?",
    "How much time do you have each week?",
    "What is your target date?",
    "By when do you want to finish? Any deadline?",
    "Do you prefer video, reading or hands-on?",
    "Which learning format suits you?",
    "Do you want to learn by watching videos?",
]


@pytest.mark.parametrize("text", FIXED_TOPICS)
def test_questions_about_time_dates_or_format_are_left_out(text: str) -> None:
    answer = ask(short(text), short("Which docs will it answer from?"))

    assert [q.text for q in validated_questions(answer)] == ["Which docs will it answer from?"]


def test_left_out_questions_do_not_count_towards_the_three() -> None:
    answer = ask(short(FIXED_TOPICS[0]), *(short(f"Question {n}?") for n in range(1, 5)))

    assert len(validated_questions(answer)) == 3


@pytest.mark.parametrize(
    "text", ["Should it answer in real-time?", "Which runtime will you deploy to?"]
)
def test_words_that_only_contain_a_fixed_topic_are_not_left_out(text: str) -> None:
    assert [q.text for q in validated_questions(ask(short(text)))] == [text]


def test_only_answered_questions_are_kept_tidied_and_at_most_three() -> None:
    questions = ["Which kind?", "Which docs?", "Which cloud?", "Which team?", "Fifth?"]
    answers = [" Q&A  over docs ", "   ", "AWS", "Platform", "dropped"]

    assert answered(questions, answers) == (
        FollowUpAnswer("Which kind?", "Q&A over docs"),
        FollowUpAnswer("Which cloud?", "AWS"),
    )


def test_a_nul_only_a_tampered_form_sends_is_left_out() -> None:
    assert answered(["Which\x00 one?"], ["This\x00 one"]) == (
        FollowUpAnswer("Which one?", "This one"),
    )


def test_answers_are_cut_to_the_maximum_length() -> None:
    long_text = "x" * (MAX_QUESTION_LENGTH + 50)

    (answer,) = answered([long_text], [long_text])

    assert len(answer.question) == len(answer.answer) == MAX_QUESTION_LENGTH


def test_answers_become_context_lines_for_later_llm_calls() -> None:
    answers = (FollowUpAnswer("Which kind?", "Q&A over docs"), FollowUpAnswer("Cloud?", "AWS"))

    assert answers_context(answers) == "- Which kind? Q&A over docs\n- Cloud? AWS"
    assert answers_context(()) == "none"


def question_variables(profile: Sequence[RatedSkill]) -> dict[str, str]:
    return follow_up_input("Python backend", GoalType.ROLE, profile)


def step_text_variables(profile: Sequence[RatedSkill]) -> dict[str, str]:
    path = PathBrief("Python backend", GoalType.ROLE, LearningFormat.READING, tuple(profile))
    return step_text_input(path, StepBrief(1, "Git", None, Level.BEGINNER))


PROMPT_VARIABLES = pytest.mark.parametrize(
    "variables", [question_variables, step_text_variables], ids=["questions", "step text"]
)


@PROMPT_VARIABLES
def test_the_prompts_get_the_profile_as_one_untrusted_block_with_levels_and_years(
    variables: Callable[[Sequence[RatedSkill]], dict[str, str]],
) -> None:
    profile = (
        RatedSkill("Python", Level.INTERMEDIATE, 2),
        RatedSkill("Rust", Level.BEGINNER, 1),
    )

    assert variables(profile)["profile"] == (
        "<<<CURRENT_SKILLS\n- Python: Intermediate, 2 years\n- Rust: Beginner, 1 year\n"
        "CURRENT_SKILLS>>>"
    )


@PROMPT_VARIABLES
def test_the_prompts_say_none_for_an_empty_profile(
    variables: Callable[[Sequence[RatedSkill]], dict[str, str]],
) -> None:
    assert variables(())["profile"] == "none"
