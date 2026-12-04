"""Capability 2 — gap analysis, through the HTTP seam (TestClient + temporary SQLite)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain.goal_templates import GoalTemplateError
from app.main import create_app


def test_the_app_does_not_start_with_an_invalid_goal_template(
    settings: Settings, tmp_path: Path
) -> None:
    broken = tmp_path / "goal_templates.json"
    target = {"skill_id": 999_999, "level": "Beginner", "priority": 1}
    broken.write_text(
        json.dumps([{"id": "x", "name": "X", "keywords": ["x"], "targets": [target]}])
    )
    app = create_app(settings.model_copy(update={"goal_templates_path": broken}))

    with pytest.raises(GoalTemplateError, match="999999"), TestClient(app):
        pass
