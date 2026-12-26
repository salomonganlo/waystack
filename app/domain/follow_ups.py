"""Follow-up questions: what the LLM may ask to make a goal precise, and how its questions
are checked before they become form fields. Pure: no I/O."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, Field

from app.domain.evidence import FOLLOW_UP_ANSWERS, untrusted
from app.domain.unusable_answer import UnusableAnswer

MAX_QUESTIONS = 3
MAX_QUESTION_LENGTH = 200  # characters, for a question and for each of its options
MIN_OPTIONS, MAX_OPTIONS = 2, 5

# Words of the fixed questions (hours per week, target date, preferred format): a generated
# question using one is a duplicate and is left out. Whole words only, so "real-time"
# and "runtime" stay.
FIXED_TOPIC_WORDS = frozenset(
    {
        "hour", "hours", "week", "weeks", "weekly", "month", "months", "time", "timeline",
        "schedule", "date", "dates", "deadline", "when",
        "format", "formats", "video", "videos", "reading", "hands-on", "watching",
    }
)  # fmt: skip
_WORD = re.compile(r"[a-z]+(?:-[a-z]+)*")


class QuestionKind(StrEnum):
    """How a follow-up question is answered."""

    SINGLE_CHOICE = "single choice"
    SHORT_TEXT = "short text"


class SuggestedQuestion(BaseModel):
    """One follow-up question as the LLM suggests it."""

    text: str = Field(description="The question, at most 200 characters.")
    kind: QuestionKind = Field(description="single choice, or short text.")
    options: list[str] = Field(
        default_factory=list[str], description="For a single choice: 2 to 5 options."
    )


class FollowUpQuestions(BaseModel):
    """Questions that make the developer's goal precise."""

    questions: list[SuggestedQuestion] = Field(description=f"At most {MAX_QUESTIONS} questions.")


@dataclass(frozen=True, slots=True)
class FollowUp:
    """A checked follow-up question, ready to be a form field."""

    text: str
    kind: QuestionKind
    options: tuple[str, ...] = ()


class InvalidFollowUps(UnusableAnswer):
    """The LLM's questions break a rule: too long, empty, or a choice with too few or too
    many options."""


def validated_questions(answer: FollowUpQuestions) -> tuple[FollowUp, ...]:
    """The first `MAX_QUESTIONS` questions of `answer` that do not repeat a fixed question,
    tidied; raise `InvalidFollowUps` if any of them breaks a rule, so the whole answer
    counts as a failure."""
    new = [question for question in answer.questions if not _asks_a_fixed_question(question)]
    return tuple(map(_follow_up, new[:MAX_QUESTIONS]))


def _asks_a_fixed_question(question: SuggestedQuestion) -> bool:
    return not FIXED_TOPIC_WORDS.isdisjoint(_WORD.findall(question.text.casefold()))


def _follow_up(question: SuggestedQuestion) -> FollowUp:
    text = _tidy(question.text)
    if question.kind is QuestionKind.SHORT_TEXT:
        return FollowUp(text, question.kind)
    options = tuple(map(_tidy, question.options))
    if not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
        raise InvalidFollowUps(f"a single choice needs {MIN_OPTIONS} to {MAX_OPTIONS} options")
    return FollowUp(text, question.kind, options)


def _tidy(text: str) -> str:
    """`text` with its spaces collapsed; raise `InvalidFollowUps` if empty or too long."""
    tidy = " ".join(text.split())
    if not tidy or len(tidy) > MAX_QUESTION_LENGTH:
        raise InvalidFollowUps(
            f"a question or option must have 1 to {MAX_QUESTION_LENGTH} characters"
        )
    return tidy


@dataclass(frozen=True, slots=True)
class FollowUpAnswer:
    """The developer's answer to one follow-up question, kept on the roadmap."""

    question: str
    answer: str


def answered(questions: Sequence[str], answers: Sequence[str]) -> tuple[FollowUpAnswer, ...]:
    """The answered ones of the form's (at most `MAX_QUESTIONS`) questions, paired by
    position and tidied. A blank answer is a skipped question; text past
    `MAX_QUESTION_LENGTH` is cut and a NUL left out, since only a tampered form sends them."""
    pairs = zip(questions[:MAX_QUESTIONS], answers, strict=False)
    tidied = ((_cut(question), _cut(answer)) for question, answer in pairs)
    return tuple(FollowUpAnswer(q, a) for q, a in tidied if q and a)


def answers_context(answers: Iterable[FollowUpAnswer]) -> str:
    """The answers as prompt lines for later LLM calls on the roadmap; "none" if none."""
    return "\n".join(f"- {a.question} {a.answer}" for a in answers) or "none"


def answers_block(answers: Sequence[FollowUpAnswer]) -> str:
    """The answers as an untrusted block for a prompt; the plain "none" if none."""
    return untrusted(FOLLOW_UP_ANSWERS, answers_context(answers)) if answers else "none"


def _cut(text: str) -> str:
    return " ".join(text.replace("\x00", "").split())[:MAX_QUESTION_LENGTH]
