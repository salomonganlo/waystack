"""Evaluator groundwork for goal interpretation (#41).

    uv run python -m evals.goal_interpretation

runs the planner graph over the versioned dataset `goal_interpretation.v1.json` and prints
a score. Offline it uses whatever chat models the settings configure (none: the template
fallback). With LangSmith switched on and a key set, it also uploads the dataset and runs
an experiment. The data is invented.

Its paid calls go through the ledger and the budget of `DATABASE_URL`, as the app's do, for no
developer: `scripts/ai_spending.py` shows them. Agents set their own address (D34).
"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
from typing import Annotated, Any

from langsmith import Client
from pydantic import BaseModel, ConfigDict, Field

from app.agent.graph import PlannerContext, plan_goal
from app.config import Settings
from app.db import create_db_engine
from app.domain.goal_templates import GoalTemplate, load_goal_templates
from app.domain.profile import GoalType
from app.domain.skill_graph import load_skill_graph
from app.ledger import Ledger, LedgerMeter
from app.llm.factory import build_chat_models
from app.llm.paid_calls import CallMeter

DATASET_PATH = Path(__file__).with_name("goal_interpretation.v1.json")
EXPERIMENT_PREFIX = "goal-interpretation"


class GoalInputs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    goal_text: str = Field(min_length=1)
    goal_type: GoalType


class ExpectedOutputs(BaseModel):
    """The goal template and the skill-graph ids a good interpretation reaches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template: str
    skill_ids: Annotated[tuple[int, ...], Field(min_length=1)]


class Example(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    inputs: GoalInputs
    outputs: ExpectedOutputs


class Dataset(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: int
    description: str
    examples: tuple[Example, ...]


def load_dataset(path: Path = DATASET_PATH) -> Dataset:
    return Dataset.model_validate_json(path.read_bytes())


class Interpretation(BaseModel):
    """What the planner reached for one goal, and whether the AI (not the fallback) did."""

    model_config = ConfigDict(frozen=True)

    template: str | None
    skill_ids: tuple[int, ...]
    ai_available: bool


def closest_template_id(skill_ids: set[int], templates: Mapping[str, GoalTemplate]) -> str | None:
    """The template sharing the most target skills with `skill_ids` (a tie: the first);
    None when none is shared."""
    best, best_shared = None, 0
    for template in templates.values():
        shared = len(skill_ids & {target.skill_id for target in template.targets})
        if shared > best_shared:
            best, best_shared = template.id, shared
    return best


async def interpret(inputs: GoalInputs, context: PlannerContext) -> Interpretation:
    """Runs the planner graph on one goal."""
    result = await plan_goal(inputs.goal_text, inputs.goal_type, context)
    targets = result.value.targets if result.value else ()
    skill_ids = sorted({target.skill for target in targets if isinstance(target.skill, int)})
    return Interpretation(
        template=closest_template_id(set(skill_ids), context.goal_templates),
        skill_ids=tuple(skill_ids),
        ai_available=result.ai_available,
    )


# The evaluators take and return plain dicts: that is the form LangSmith calls them in.


def template_match(
    outputs: Mapping[str, Any], reference_outputs: Mapping[str, Any]
) -> dict[str, Any]:
    """Evaluator: the interpretation reached the expected goal template (1 or 0)."""
    return {"key": "template_match", "score": outputs["template"] == reference_outputs["template"]}


def skill_recall(
    outputs: Mapping[str, Any], reference_outputs: Mapping[str, Any]
) -> dict[str, Any]:
    """Evaluator: the share of the expected skill ids the interpretation reached."""
    expected = set(reference_outputs["skill_ids"])
    return {
        "key": "skill_recall",
        "score": len(expected & set(outputs["skill_ids"])) / len(expected),
    }


@dataclass(frozen=True, slots=True)
class Report:
    """Mean evaluator results over a dataset; `score` is the mean of the two metrics."""

    template_accuracy: float
    skill_recall: float
    ai_answers: int
    examples: int

    @property
    def score(self) -> float:
        return fmean((self.template_accuracy, self.skill_recall))


async def evaluate_offline(dataset: Dataset, context: PlannerContext) -> Report:
    """Scores the planner over `dataset` in this process: no LangSmith needed."""
    interpretations = [await interpret(example.inputs, context) for example in dataset.examples]
    pairs = [
        (found.model_dump(), example.outputs.model_dump())
        for found, example in zip(interpretations, dataset.examples, strict=True)
    ]
    return Report(
        template_accuracy=fmean(float(template_match(*pair)["score"]) for pair in pairs),
        skill_recall=fmean(skill_recall(*pair)["score"] for pair in pairs),
        ai_answers=sum(found.ai_available for found in interpretations),
        examples=len(dataset.examples),
    )


async def run_experiment(client: Client, dataset: Dataset, context: PlannerContext) -> float:
    """Uploads `dataset` once (named by its version), runs the planner over it as a
    LangSmith experiment and returns the mean of its evaluator scores."""
    if not client.has_dataset(dataset_name=dataset.name):
        created = client.create_dataset(
            dataset_name=dataset.name,
            description=dataset.description,
            metadata={"version": dataset.version},
        )
        client.create_examples(
            dataset_id=created.id,
            examples=[example.model_dump(mode="json") for example in dataset.examples],
        )

    async def target(inputs: dict[str, Any]) -> dict[str, Any]:
        # Inside the experiment's run the tracing scope leaves tracing to the experiment,
        # so the graph's inner runs nest under it.
        return (await interpret(GoalInputs.model_validate(inputs), context)).model_dump()

    results = await client.aevaluate(
        target,
        data=dataset.name,
        evaluators=[template_match, skill_recall],
        experiment_prefix=EXPERIMENT_PREFIX,
        metadata={"dataset_version": dataset.version},
        max_concurrency=1,
    )
    scores = [
        float(evaluation.score or 0)
        async for row in results
        for evaluation in row["evaluation_results"].get("results", [])
    ]
    return fmean(scores) if scores else 0.0


def planner_context(settings: Settings, meter: CallMeter) -> PlannerContext:
    graph = load_skill_graph(settings.skill_graph_path)
    return PlannerContext(
        chat_models=build_chat_models(settings, meter=meter),
        skill_graph=graph,
        goal_templates=load_goal_templates(settings.goal_templates_path, graph),
        deadline_seconds=settings.llm_deadline_seconds,
    )


async def _score(settings: Settings, meter: CallMeter) -> None:
    context, dataset = planner_context(settings, meter), load_dataset()
    if (tracing := context.chat_models.tracing) is not None:
        print(f"{dataset.name}: LangSmith experiment")
        print(f"score: {await run_experiment(tracing.client, dataset, context):.2f}")
        return
    report = await evaluate_offline(dataset, context)
    print(f"{dataset.name}: {report.examples} goals, {report.ai_answers} answered by the AI")
    print(f"template accuracy: {report.template_accuracy:.2f}")
    print(f"skill recall: {report.skill_recall:.2f}")
    print(f"score: {report.score:.2f}")


def main(settings: Settings | None = None) -> None:
    """Scores the planner over the dataset; a LangSmith experiment when tracing is on."""
    logging.basicConfig(level=logging.WARNING)
    settings = settings or Settings()
    engine = create_db_engine(settings.database_url, settings.database_busy_timeout_seconds)
    try:
        asyncio.run(_score(settings, LedgerMeter(Ledger(engine, settings.budget))))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
