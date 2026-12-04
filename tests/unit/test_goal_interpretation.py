"""Goal interpretation: the LLM's answer checked against the skill graph, and the keyword
fallback to the closest goal template. Pure functions, no LLM."""

import pytest

from app.domain.goal_interpretation import (
    MAX_TARGETS,
    GoalInterpretation,
    GoalTarget,
    InvalidInterpretation,
    SuggestedTarget,
    validated_targets,
)
from app.domain.goal_templates import closest_template, load_goal_templates
from app.domain.profile import Level
from app.domain.skill_graph import load_skill_graph
from tests.conftest import isolated_settings

GRAPH = load_skill_graph(isolated_settings().skill_graph_path)
TEMPLATES = load_goal_templates(isolated_settings().goal_templates_path, GRAPH)
PYTHON, SQL, FASTAPI = 75, 92, 430


def suggest(*targets: SuggestedTarget) -> GoalInterpretation:
    return GoalInterpretation(targets=list(targets))


def test_graph_ids_and_custom_skills_become_targets_in_priority_order() -> None:
    answer = suggest(
        SuggestedTarget(skill_id=FASTAPI, level="Intermediate", priority=2),
        SuggestedTarget(custom_skill="Rust", level="Beginner", priority=3),
        SuggestedTarget(skill_id=PYTHON, level="Advanced", priority=1),
    )

    assert validated_targets(answer, GRAPH) == (
        GoalTarget(PYTHON, Level.ADVANCED, 1),
        GoalTarget(FASTAPI, Level.INTERMEDIATE, 2),
        GoalTarget("Rust", Level.BEGINNER, 3),
    )


def test_unknown_ids_invalid_levels_and_empty_suggestions_are_dropped() -> None:
    answer = suggest(
        SuggestedTarget(skill_id=99999, level="Beginner"),
        SuggestedTarget(skill_id=SQL, level="Guru"),
        SuggestedTarget(level="Beginner"),
        SuggestedTarget(custom_skill="   ", level="Beginner"),
        SuggestedTarget(skill_id=PYTHON, level="intermediate"),
    )

    assert validated_targets(answer, GRAPH) == (GoalTarget(PYTHON, Level.INTERMEDIATE, 1),)


def test_a_repeated_skill_keeps_its_first_suggestion() -> None:
    answer = suggest(
        SuggestedTarget(skill_id=PYTHON, level="Advanced", priority=1),
        SuggestedTarget(skill_id=PYTHON, level="Beginner", priority=1),
    )

    assert validated_targets(answer, GRAPH) == (GoalTarget(PYTHON, Level.ADVANCED, 1),)


def test_a_custom_skill_named_like_a_graph_skill_is_that_graph_skill() -> None:
    answer = suggest(SuggestedTarget(custom_skill=" python ", level="Beginner"))

    assert validated_targets(answer, GRAPH) == (GoalTarget(PYTHON, Level.BEGINNER, 1),)


def test_more_than_15_targets_are_truncated_keeping_the_highest_priorities() -> None:
    late = [
        SuggestedTarget(custom_skill=f"Late {n}", level="Beginner", priority=9) for n in range(5)
    ]
    early = [
        SuggestedTarget(custom_skill=f"Early {n}", level="Beginner", priority=1) for n in range(15)
    ]

    targets = validated_targets(suggest(*late, *early), GRAPH)

    assert len(targets) == MAX_TARGETS == 15
    assert [target.skill for target in targets] == [f"Early {n}" for n in range(15)]


def test_zero_valid_targets_is_a_failure() -> None:
    with pytest.raises(InvalidInterpretation):
        validated_targets(suggest(SuggestedTarget(skill_id=99999, level="Beginner")), GRAPH)
    with pytest.raises(InvalidInterpretation):
        validated_targets(suggest(), GRAPH)


@pytest.mark.parametrize(
    ("goal", "template_id"),
    [
        ("I want to build APIs with FastAPI", "python-backend"),
        ("kubernetes and terraform", "devops-engineer"),
        ("A RAG chatbot with LangChain", "ai-engineer"),
        ("Next.js web apps", "react-frontend"),  # a keyword with a dot
        ("Set up CI/CD", "devops-engineer"),  # a keyword with a slash
    ],
)
def test_a_free_text_goal_falls_back_to_the_template_with_most_keyword_matches(
    goal: str, template_id: str
) -> None:
    template = closest_template(goal, TEMPLATES.values())

    assert template is not None
    assert template.id == template_id


def test_a_keyword_tie_goes_to_the_first_template() -> None:
    template = closest_template("python and react", TEMPLATES.values())

    assert template is not None
    assert template.id == "python-backend"


@pytest.mark.parametrize("goal", ["Learn to knit", "rapid prototyping", ""])
def test_no_keyword_match_means_no_template(goal: str) -> None:
    # "rapid" contains "api" and "prototyping" contains "ui", but not as words.
    assert closest_template(goal, TEMPLATES.values()) is None
