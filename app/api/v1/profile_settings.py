"""JSON API: the settings of the skill profile, domain experience, the runway and the
preferred model. None of them re-plans a path."""

from datetime import date
from typing import Self

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.v1.ai import ChatModelOut
from app.api.v1.dependencies import ApiRoadmaps
from app.api.v1.problems import (
    API_PREFIX,
    NOT_FOUND,
    PROFILE_CHANGED,
    WRITE_PROBLEMS,
    ProblemError,
    checked,
    invalid,
    problem_responses,
)
from app.api.v1.profile import Years
from app.api.v1.schemas import RequestModel
from app.domain.budget import AllowanceUse, Period
from app.domain.domains import DOMAINS, MAX_DOMAIN_NAME, checked_domain, domain_key
from app.domain.runway import MAX_RUNWAY_MONTHS, RunwayStatus, parse_runway
from app.llm.factory import ChatModels
from app.models import DomainExperience
from app.profile_settings import (
    choose_model,
    domain_rows,
    find_domain,
    rate_domain,
    remove_domain_experience,
    store_domain,
)
from app.roadmap_page import developer_runway
from app.roadmaps import Roadmaps
from app.web import ConfiguredModels, RowId, Today, own_allowance_use

router = APIRouter(prefix="/profile", tags=["Profile settings"])


class DomainYears(RequestModel):
    """How long the developer has worked in a domain."""

    years: Years


class NewDomain(DomainYears):
    """An industry the developer has worked in."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"domain": "fintech", "years": 3}]})

    domain: str = Field(
        description=f"1 to {MAX_DOMAIN_NAME} characters, for example {', '.join(DOMAINS)}."
    )


class DomainExperienceOut(BaseModel):
    """An industry the developer has worked in, with whole years."""

    id: int
    domain: str
    years: int

    @classmethod
    def of(cls, row: DomainExperience) -> Self:
        assert row.id is not None  # a stored row
        return cls(id=row.id, domain=row.domain, years=row.years)


@router.get("/domain-choices", operation_id="list_domain_choices")
def list_domain_choices() -> list[str]:
    """The domains to offer wherever one is asked for; any other name is fine too."""
    return list(DOMAINS)


@router.get("/domains", operation_id="list_domains")
def list_domains(roadmaps: ApiRoadmaps) -> list[DomainExperienceOut]:
    """The developer's domain experience, by domain."""
    return [DomainExperienceOut.of(row) for row in domain_rows(roadmaps)]


@router.post(
    "/domains",
    operation_id="add_domain",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": DomainExperienceOut,
            "description": "The domain was in the profile already: its years are updated",
        },
        **problem_responses(*WRITE_PROBLEMS, PROFILE_CHANGED),
    },
)
def add_domain(roadmaps: ApiRoadmaps, new: NewDomain, response: Response) -> DomainExperienceOut:
    """Add a domain, or update the years of one the developer has, in any spelling."""
    name = checked("body.domain", checked_domain, new.domain)
    if not store_domain(roadmaps, name, new.years):
        response.status_code = status.HTTP_200_OK
    for row in domain_rows(roadmaps):
        if row.domain_key == domain_key(name):
            response.headers["Location"] = f"{API_PREFIX}/profile/domains/{row.id}"
            return DomainExperienceOut.of(row)
    raise ProblemError(PROFILE_CHANGED, "Another request just removed this domain.")


def _own_domain(roadmaps: Roadmaps, domain_id: int) -> DomainExperience:
    found = find_domain(roadmaps, domain_id)
    if found is None:
        raise ProblemError(NOT_FOUND, "No such domain in your profile.")
    return found


@router.put(
    "/domains/{domain_id}",
    operation_id="rate_domain",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def change_domain_years(
    roadmaps: ApiRoadmaps, domain_id: RowId, changed: DomainYears
) -> DomainExperienceOut:
    """Change the years of one domain."""
    rate_domain(roadmaps, _own_domain(roadmaps, domain_id), changed.years)
    return DomainExperienceOut.of(  # a concurrent request may have removed it
        _own_domain(roadmaps, domain_id)
    )


@router.delete(
    "/domains/{domain_id}",
    operation_id="remove_domain",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def remove_domain(roadmaps: ApiRoadmaps, domain_id: RowId) -> None:
    """Remove one domain from the profile."""
    remove_domain_experience(roadmaps, _own_domain(roadmaps, domain_id))


class Runway(RequestModel):
    """How long the developer can go before they need income from their path."""

    duration: str = Field(
        max_length=40,
        description=f"Whole weeks or months, up to {MAX_RUNWAY_MONTHS} months; a month is 30 days.",
        examples=["6 months", "10 weeks"],
    )


class RunwayOut(BaseModel):
    """The developer's runway. It is only ever used to work out dates."""

    set_on: date = Field(description="The day it was set or last confirmed.")
    end: date
    duration: str | None = Field(description="In words, from the day it was set.")
    stale: bool = Field(description="Set long enough ago to ask whether it still holds.")
    passed: bool

    @classmethod
    def of(cls, runway: RunwayStatus) -> Self:
        return cls(
            set_on=runway.set_on,
            end=runway.end,
            duration=runway.duration,
            stale=runway.stale,
            passed=runway.passed,
        )


def _own_runway(roadmaps: Roadmaps, today: date) -> RunwayOut:
    runway = developer_runway(roadmaps.developer, today)
    if runway is None:
        raise ProblemError(NOT_FOUND, "You have not set a runway.")
    return RunwayOut.of(runway)


@router.get("/runway", operation_id="get_runway", responses=problem_responses(NOT_FOUND))
def get_runway(roadmaps: ApiRoadmaps, today: Today) -> RunwayOut:
    """The runway; not found when none is set."""
    return _own_runway(roadmaps, today)


@router.put(
    "/runway",
    operation_id="set_runway",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def set_runway(roadmaps: ApiRoadmaps, today: Today, runway: Runway) -> RunwayOut:
    """Set the runway as a duration from today. Every roadmap's learning deadline follows."""
    end = checked("body.duration", lambda text: parse_runway(text, today), runway.duration)
    roadmaps.set_runway(end, today)
    return _own_runway(roadmaps, today)


@router.post(
    "/runway/confirmation",
    operation_id="confirm_runway",
    responses=problem_responses(*WRITE_PROBLEMS, NOT_FOUND),
)
def confirm_runway(roadmaps: ApiRoadmaps, today: Today) -> RunwayOut:
    """Start the same duration again from today."""
    roadmaps.confirm_runway(today)
    return _own_runway(roadmaps, today)


@router.delete(
    "/runway",
    operation_id="clear_runway",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=problem_responses(*WRITE_PROBLEMS),
)
def clear_runway(roadmaps: ApiRoadmaps, today: Today) -> None:
    """Delete the runway, if any: roadmaps go back to their target date."""
    roadmaps.set_runway(None, today)


class PreferredModel(RequestModel):
    """The chat model to ask first."""

    preferred_model: str | None = Field(
        description="The `name` of one of the choices; null for the default order.",
        examples=["openai:gpt-x"],
    )


class PreferredModelOut(BaseModel):
    """Which configured chat model is asked first. When it fails the others are asked in
    order, and the answer says so in `model_switch`."""

    preferred_model: str | None = Field(
        description="None for the default order, also used when it is no longer configured."
    )
    choices: list[ChatModelOut] = Field(description="The configured models, in default order.")


def _model_out(roadmaps: Roadmaps, models: ChatModels) -> PreferredModelOut:
    return PreferredModelOut(
        preferred_model=roadmaps.developer.preferred_model,
        choices=[ChatModelOut.of(choice) for choice in models.distinct_choices],
    )


@router.get("/preferred-model", operation_id="get_preferred_model")
def get_preferred_model(roadmaps: ApiRoadmaps, models: ConfiguredModels) -> PreferredModelOut:
    """The preferred model, and the ones to choose from."""
    return _model_out(roadmaps, models)


@router.put(
    "/preferred-model",
    operation_id="set_preferred_model",
    responses=problem_responses(*WRITE_PROBLEMS),
)
def set_preferred_model(
    roadmaps: ApiRoadmaps, models: ConfiguredModels, preferred: PreferredModel
) -> PreferredModelOut:
    """Choose the model to ask first, among the configured ones."""
    try:
        choose_model(roadmaps, models, preferred.preferred_model)
    except ValueError as exc:
        raise invalid("body.preferred_model", str(exc)) from exc
    return _model_out(roadmaps, models)


class AllowanceUseOut(BaseModel):
    """How much of the AI allowance is used in one period, a calendar one in UTC."""

    period: Period
    percent_used: int = Field(
        ge=0,
        le=100,
        description="Rounded down, with calls under way at their highest cost. A call that does"
        " not fit in what is left is refused, so AI can stop a little before 100.",
    )
    resets_on: date = Field(description="The day the next period starts, at 00:00 UTC.")

    @classmethod
    def of(cls, use: AllowanceUse) -> Self:
        return cls(period=use.period, percent_used=use.percent, resets_on=use.resets_on)


class AllowanceOut(BaseModel):
    """The developer's own AI allowance."""

    periods: list[AllowanceUseOut] = Field(
        description="The month and the day; empty where no allowance applies."
    )


@router.get("/ai-allowance", operation_id="get_ai_allowance")
def get_ai_allowance(request: Request, roadmaps: ApiRoadmaps) -> AllowanceOut:
    """How much of your AI allowance you have used, and when it starts again. On the hosted
    site it belongs to your email address, so earlier use with it counts too."""
    used = own_allowance_use(request, roadmaps.session, roadmaps.developer)
    return AllowanceOut(periods=[AllowanceUseOut.of(use) for use in used])
