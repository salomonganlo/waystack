"""Goal templates: hand-written data, validated against the skill graph at load time."""

import json
from pathlib import Path

import pytest

from app.domain.goal_templates import GoalTemplateError, load_goal_templates
from app.domain.skill_graph import load_skill_graph
from tests.conftest import isolated_settings

GRAPH = load_skill_graph(isolated_settings().skill_graph_path)


def test_the_six_shipped_goal_templates_load_against_the_real_graph() -> None:
    templates = load_goal_templates(isolated_settings().goal_templates_path, GRAPH)

    assert [template.name for template in templates.values()] == [
        "Python backend",
        "React frontend",
        "DevOps engineer",
        "AI engineer",
        "Flutter mobile",
        "Data engineer",
    ]
    for template in templates.values():
        assert template.targets
        assert template.keywords
        assert all(target.skill_id in GRAPH for target in template.targets)


def write_templates(tmp_path: Path, targets: list[dict[str, object]]) -> Path:
    path = tmp_path / "goal_templates.json"
    record = {"id": "broken", "name": "Broken", "keywords": ["x"], "targets": targets}
    path.write_text(json.dumps([record]))
    return path


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ({"skill_id": 999_999, "level": "Beginner", "priority": 1}, "999999"),
        ({"skill_id": 75, "level": "Guru", "priority": 1}, "level"),
        ({"skill_id": 75, "level": "Beginner"}, "priority"),
    ],
    ids=["unknown-skill", "bad-level", "no-priority"],
)
def test_an_invalid_goal_template_fails_with_a_clear_error(
    tmp_path: Path, target: dict[str, object], message: str
) -> None:
    path = write_templates(tmp_path, [target])

    with pytest.raises(GoalTemplateError, match=message) as error:
        load_goal_templates(path, GRAPH)

    assert "goal_templates.json" in str(error.value)


def test_a_skill_listed_twice_in_one_template_is_refused(tmp_path: Path) -> None:
    python = {"skill_id": 75, "level": "Beginner", "priority": 1}
    path = write_templates(tmp_path, [python, python])

    with pytest.raises(GoalTemplateError, match="twice"):
        load_goal_templates(path, GRAPH)
