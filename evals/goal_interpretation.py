"""Evaluator groundwork for goal interpretation (#41).

    uv run python -m evals.goal_interpretation

runs the planner graph over the versioned dataset `goal_interpretation.v1.json` and prints
a score. Offline it uses whatever chat models the settings configure (none: the template
fallback). With LangSmith switched on and a key set, it also uploads the dataset and runs
an experiment. The data is invented.
"""

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from langsmith import Client
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.agent.graph import PlannerContext, plan_goal
from app.config import Settings
from app.domain.goal_templates import GoalTemplate, load_goal_templates
from app.domain.profile import GoalType
from app.domain.skill_graph import load_skill_graph
from app.llm.factory import build_chat_models

DATASET_PATH = Path(__file__).with_name("goal_interpretation.v1.json")
EXPERIMENT_PREFIX = "goal-interpretation"


class GoalInputs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    goal_text: str = Field(min_length=1)
    goal_type: str


class ExpectedOutputs(BaseModel):
    """The goal template and the skill-graph ids a good interpretation reaches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template: str
    skill_ids: tuple[int, ...]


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
    return TypeAdapter(Dataset).validate_json(path.read_bytes())


def closest_template_id(skill_ids: set[int], templates: Mapping[str, GoalTemplate]) -> str | None:
    """The template sharing the most target skills with `skill_ids` (a tie: the first);
    None when none is shared."""
    best, best_shared = None, 0
    for template in templates.values():
        shared = len(skill_ids & {target.skill_id for target in template.targets})
        if shared > best_shared:
            best, best_shared = template.id, shared
    return best


async def interpret(inputs: Mapping[str, Any], context: PlannerContext) -> dict[str, Any]:
    """Runs the planner graph on one goal: the reached template, skill ids and who answered."""
    result = await plan_goal(str(inputs["goal_text"]), GoalType(inputs["goal_type"]), context)
    targets = result.value.targets if result.value else ()
    skill_ids = sorted({target.skill for target in targets if isinstance(target.skill, int)})
    return {
        "template": closest_template_id(set(skill_ids), context.goal_templates),
        "skill_ids": skill_ids,
        "ai_available": result.ai_available,
    }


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
        return (self.template_accuracy + self.skill_recall) / 2


async def evaluate_offline(dataset: Dataset, context: PlannerContext) -> Report:
    """Scores the planner over `dataset` in this process: no LangSmith needed."""
    matches: list[float] = []
    recalls: list[float] = []
    ai_answers = 0
    for example in dataset.examples:
        outputs = await interpret(example.inputs.model_dump(), context)
        expected = example.outputs.model_dump()
        matches.append(float(template_match(outputs, expected)["score"]))
        recalls.append(skill_recall(outputs, expected)["score"])
        ai_answers += outputs["ai_available"]
    count = len(dataset.examples)
    return Report(sum(matches) / count, sum(recalls) / count, ai_answers, count)


def run_experiment(client: Client, dataset: Dataset, context: PlannerContext) -> float:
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
    # The experiment traces its own runs: the model's tracer would add loose duplicates.
    untraced = replace(context, chat_models=replace(context.chat_models, callbacks=()))

    def target(inputs: dict[str, Any]) -> dict[str, Any]:
        return asyncio.run(interpret(inputs, untraced))

    results = client.evaluate(
        target,
        data=dataset.name,
        evaluators=[template_match, skill_recall],
        experiment_prefix=EXPERIMENT_PREFIX,
        metadata={"dataset_version": dataset.version},
        max_concurrency=1,
    )
    return _mean_score(results)


def _mean_score(results: Iterable[Any]) -> float:
    """The mean evaluator score of an experiment's rows (rows without scores count 0)."""
    scores = [
        float(evaluation.score or 0)
        for row in results
        for evaluation in row["evaluation_results"]["results"]
    ]
    return sum(scores) / len(scores) if scores else 0.0


def planner_context(settings: Settings) -> PlannerContext:
    graph = load_skill_graph(settings.skill_graph_path)
    return PlannerContext(
        chat_models=build_chat_models(settings),
        skill_graph=graph,
        goal_templates=load_goal_templates(settings.goal_templates_path, graph),
        ai_outage=settings.ai_outage,
        deadline_seconds=settings.llm_deadline_seconds,
    )


def main(settings: Settings | None = None) -> None:
    """Scores the planner over the dataset; a LangSmith experiment when tracing is on."""
    logging.basicConfig(level=logging.WARNING)
    settings = settings or Settings()
    context, dataset = planner_context(settings), load_dataset()
    key = settings.langsmith_api_key
    if settings.langsmith_tracing and key is not None:
        client = Client(api_key=key.get_secret_value())
        print(f"{dataset.name}: LangSmith experiment")
        print(f"score: {run_experiment(client, dataset, context):.2f}")
        return
    report = asyncio.run(evaluate_offline(dataset, context))
    print(f"{dataset.name}: {report.examples} goals, {report.ai_answers} answered by the AI")
    print(f"template accuracy: {report.template_accuracy:.2f}")
    print(f"skill recall: {report.skill_recall:.2f}")
    print(f"score: {report.score:.2f}")


if __name__ == "__main__":
    main()
