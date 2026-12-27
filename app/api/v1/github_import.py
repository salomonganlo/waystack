"""JSON API: import from GitHub. The skills detected from a public username are only
answered, never stored; the developer confirms the ones to put in their profile."""

from typing import Annotated, Self

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.v1.dependencies import ApiRoadmaps
from app.api.v1.problems import (
    PROFILE_CHANGED,
    TOO_MANY_IMPORTS,
    WRITE_PROBLEMS,
    ProblemError,
    invalid,
    problem_responses,
)
from app.api.v1.profile import ProfileSkillOut, Rating
from app.api.v1.schemas import RequestModel
from app.domain.github_import import MAX_USERNAME, FailureCause, Signal, is_github_username
from app.domain.profile import Level
from app.domain.skill_graph import SkillGraph
from app.github_import import (
    INVALID_USERNAME,
    MAX_CONFIRMED_SKILLS,
    Confirmation,
    DetectedRow,
    ImportScan,
    Outcome,
    ProfileChanged,
    TooManyImports,
    confirm_skills,
    detected_rows,
    scan_github,
)
from app.roadmaps import Roadmaps
from app.skill_profile import ProfileError, checked_custom_name, graph_skill_id, profile_rows
from app.web import CurrentTime, GitHub, ImportsPerHour

router = APIRouter(prefix="/profile/github-import", tags=["Skill profile"])


class GitHubUser(RequestModel):
    """Whose public repositories to read."""

    username: str = Field(
        description=f"Up to {MAX_USERNAME} letters, digits or single hyphens.",
        examples=["dev-example"],
    )


class ClueOut(BaseModel):
    """What points at a skill in one repository."""

    repo: str
    signal: Signal
    detail: str = Field(examples=["pyproject.toml depends on fastapi"])


class DetectedSkillOut(BaseModel):
    """A skill the repositories point at, with a suggested rating."""

    skill_id: int | None = Field(
        description="Its ID in the skill graph; none for a custom skill, known by its name."
    )
    name: str
    level: Level
    years: int
    clues: list[ClueOut]
    profile_skill: ProfileSkillOut | None = Field(
        description="The developer's own rating, when the skill is in their profile already."
    )

    @classmethod
    def of(cls, row: DetectedRow) -> Self:
        skill = row.skill
        return cls(
            skill_id=skill.skill_id,
            name=skill.name,
            level=skill.level,
            years=skill.years,
            clues=[
                ClueOut(repo=clue.repo, signal=clue.signal, detail=clue.detail)
                for clue in skill.clues
            ],
            profile_skill=ProfileSkillOut.of(row.mine) if row.mine else None,
        )


class GitHubFailure(BaseModel):
    """What GitHub would not serve: the whole user, or some repositories."""

    causes: list[FailureCause] = Field(description="Each cause once.")
    message: str = Field(description="What happened and what to do, in words fit to show.")


class GitHubImportOut(BaseModel):
    """What a public GitHub username shows. Nothing is stored."""

    repos_read: int
    detected: list[DetectedSkillOut] = Field(description="Seen in the most repositories first.")
    failure: GitHubFailure | None = Field(
        description="Set when GitHub failed: some skills, or all of them, may be missing."
    )


def _import_out(roadmaps: Roadmaps, scan: ImportScan) -> GitHubImportOut:
    return GitHubImportOut(
        repos_read=len(scan.repos),
        detected=[DetectedSkillOut.of(row) for row in detected_rows(roadmaps, scan.repos)],
        failure=GitHubFailure(causes=list(scan.causes), message=scan.notice)
        if scan.notice
        else None,
    )


@router.post(
    "",
    operation_id="detect_github_skills",
    responses=problem_responses(*WRITE_PROBLEMS, TOO_MANY_IMPORTS),
)
async def detect_github_skills(
    roadmaps: ApiRoadmaps,
    github: GitHub,
    per_hour: ImportsPerHour,
    now: CurrentTime,
    user: GitHubUser,
) -> GitHubImportOut:
    """Detect skills in a user's public repositories, to confirm with
    `POST /api/v1/profile/github-import/confirmations`. When GitHub fails the answer is
    still 200, with the cause in `failure`: skills can always be added by hand. The hosted
    site limits the imports of one developer in an hour; `Retry-After` then says how many
    seconds to wait."""
    username = user.username.strip()
    if not is_github_username(username):
        raise invalid("body.username", INVALID_USERNAME)
    try:
        scan = await scan_github(roadmaps, github, username, per_hour=per_hour, now=now)
    except TooManyImports as exc:
        wait = {"Retry-After": str(exc.wait_seconds)}
        raise ProblemError(TOO_MANY_IMPORTS, str(exc), headers=wait) from exc
    return await run_in_threadpool(_import_out, roadmaps, scan)


class ChosenSkill(Rating):
    """A detected skill to put in the profile: exactly one of `skill_id` and `name`."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"skill_id": 430, "level": "Intermediate", "years": 2}]}
    )

    skill_id: Annotated[int, Field(strict=True)] | None = Field(
        default=None, description="Of a skill in the skill graph."
    )
    name: str | None = Field(default=None, description="Of a custom skill.")
    replace: bool = Field(
        default=False,
        strict=True,
        description="Whether this rating replaces the one of a skill already in the profile.",
    )

    @model_validator(mode="after")
    def one_skill(self) -> Self:
        if (self.skill_id is None) == (self.name is None):
            raise ValueError("send either a skill_id or a name")
        return self

    def as_confirmation(self, graph: SkillGraph, location: str) -> Confirmation:
        """This choice by the rules of `app/skill_profile.py`."""
        field = "name" if self.skill_id is None else "skill_id"
        try:
            if self.skill_id is not None:
                skill_id, name = graph_skill_id(graph, self.skill_id), ""
            else:
                skill_id, name = None, checked_custom_name(graph, self.name or "")
        except ProfileError as exc:
            raise invalid(f"{location}.{field}", str(exc)) from exc
        return Confirmation(self.as_rating(), skill_id, name, replace=self.replace)


class ChosenSkills(RequestModel):
    """The detected skills the developer confirms, with their level and years as edited."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "skills": [
                        {"skill_id": 430, "level": "Intermediate", "years": 2},
                        {"name": "Rust", "level": "Beginner", "years": 1, "replace": True},
                    ]
                }
            ]
        }
    )

    skills: list[ChosenSkill] = Field(min_length=1, max_length=MAX_CONFIRMED_SKILLS)


class ConfirmedSkill(BaseModel):
    """What became of one chosen skill."""

    outcome: Outcome = Field(
        description="`added`; `replaced`, its rating is the chosen one now; or `kept`, it was in"
        " the profile and `replace` was not set."
    )
    profile_skill: ProfileSkillOut


@router.post(
    "/confirmations",
    operation_id="confirm_github_skills",
    responses=problem_responses(*WRITE_PROBLEMS, PROFILE_CHANGED),
)
def confirm_github_skills(roadmaps: ApiRoadmaps, chosen: ChosenSkills) -> list[ConfirmedSkill]:
    """Put the chosen skills in the profile, all or none, and re-plan the active roadmap
    once. A skill already there keeps its rating unless `replace` is set, and always its
    `source`."""
    confirmations = [
        skill.as_confirmation(roadmaps.graph, f"body.skills.{index}")
        for index, skill in enumerate(chosen.skills)
    ]
    try:
        outcomes = confirm_skills(roadmaps, confirmations)
    except ProfileChanged as exc:
        raise ProblemError(PROFILE_CHANGED, str(exc)) from exc
    rows = {
        row.id: row for row in profile_rows(roadmaps.session, roadmaps.graph, roadmaps.developer)
    }
    return [
        ConfirmedSkill(outcome=outcome, profile_skill=ProfileSkillOut.of(rows[stored_id]))
        for outcome, stored_id in outcomes
        if stored_id in rows  # a concurrent request may have removed it since
    ]
