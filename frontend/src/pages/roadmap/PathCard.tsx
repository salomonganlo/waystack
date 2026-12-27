import type { DeadlineOut, PathOut, RoadmapOut } from "../../api/generated/model";
import { Button, Card, muted, Working } from "../../ui";
import { DeadlineBox } from "./DeadlineBox";
import type { Enrichment } from "./enrichment";
import type { OpenSteps } from "./openSteps";
import { Aside, DeadlineStatus } from "./parts";
import { StepCard } from "./StepCard";
import { StepRefusal, UnsentEvidence } from "./StepEvidence";
import type { StepWork } from "./stepWork";
import type { Expect } from "./whatChangedPlace";
import { counted, day, skillKey, stepKey } from "./words";

interface PathCardProps {
  roadmap: RoadmapOut;
  path: PathOut;
  deadline: DeadlineOut;
  enrichment: Enrichment;
  openSteps: OpenSteps;
  work: StepWork;
  expect: Expect;
}

/** The learning path: when it ends, how far it is, and its steps in order. */
export function PathCard({
  roadmap,
  path,
  deadline,
  enrichment,
  openSteps,
  work,
  expect,
}: PathCardProps) {
  const { forecast, progress, steps } = path;
  const [firstLate] = deadline.late_step_ids;
  const { refusal, unsent } = work;
  const refusedIsHere = steps.some((step) => stepKey(steps, step) === refusal?.step);
  return (
    <Card
      id="path"
      title={
        <>
          Learning path{" "}
          <Aside>
            version {path.version} · {counted(steps.length, "step")} at{" "}
            {counted(roadmap.hours_per_week, "hour")} a week
          </Aside>
        </>
      }
    >
      <p className="mb-6 flex flex-wrap items-center gap-3 text-sm text-slate-700">
        <span>
          Expected finish:{" "}
          <strong className="font-semibold text-slate-900">{day(forecast.finish_date)}</strong> (
          {counted(forecast.weeks, "week")})
        </span>
        <DeadlineStatus path={path} deadline={deadline} />
      </p>
      <DeadlineBox roadmapId={roadmap.id} deadline={deadline} />
      <AiText enrichment={enrichment} />
      {refusal && !refusedIsHere && <StepRefusal text={refusal.text} />}
      {unsent.map((typed) => (
        <UnsentEvidence key={skillKey(typed.skill)} {...typed} />
      ))}
      {steps.length === 0 ? (
        <p className={muted}>No steps: your skill profile already covers this goal.</p>
      ) : (
        <>
          <div className="mb-6">
            <div className="mb-1 flex items-baseline justify-between text-sm text-slate-700">
              <span>
                Progress:{" "}
                <strong className="font-semibold text-slate-900">
                  {progress.done} / {progress.total}
                </strong>{" "}
                steps done
              </span>
              <span className={muted}>{progress.percent}%</span>
            </div>
            <div
              role="progressbar"
              aria-label="Steps done"
              aria-valuemin={0}
              aria-valuemax={progress.total}
              aria-valuenow={progress.done}
              className="h-2 w-full overflow-hidden rounded-full bg-slate-100"
            >
              <div
                className="h-full rounded-full bg-emerald-500"
                style={{ width: `${progress.percent}%` }}
              />
            </div>
          </div>
          {progress.complete && (
            <p className="mb-6 rounded-md border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm font-semibold text-emerald-800">
              Roadmap complete: every step is done.
            </p>
          )}
          <ol aria-label="Steps" className="space-y-4">
            {steps.flatMap((step) => {
              const isNext = step.id === path.next_step_id;
              const key = stepKey(steps, step);
              const card = (
                <StepCard
                  key={key}
                  stepKey={key}
                  roadmapId={roadmap.id}
                  step={step}
                  work={work}
                  isNext={isNext}
                  isLate={deadline.late_step_ids.includes(step.id)}
                  isOpen={openSteps.isOpen(key, isNext)}
                  onToggle={openSteps.toggle}
                  expect={expect}
                />
              );
              if (step.id !== firstLate || deadline.learning_deadline === null) return [card];
              return [
                <li
                  key="deadline"
                  className="border-t-2 border-dashed border-red-400 pt-1 text-xs font-semibold text-red-700"
                >
                  Learning deadline: {day(deadline.learning_deadline)}. Steps below end after it.
                </li>,
                card,
              ];
            })}
          </ol>
        </>
      )}
    </Card>
  );
}

/** What the AI is doing for the text of the steps. */
function AiText({ enrichment: { move, lost, held, ask } }: { enrichment: Enrichment }) {
  switch (move) {
    case "ask":
    case "wait":
      return (
        <div className="mb-4">
          <Working>
            {move === "ask" && held
              ? "AI writes your steps next… you can keep working."
              : "AI is writing your steps… you can keep working."}
          </Working>
        </div>
      );
    case "offer":
      return (
        <p className="mb-4 flex flex-wrap items-center gap-2 text-sm text-slate-500">
          {lost ? "The AI request got no answer." : "Some AI additions could not be made."}
          <Button look="secondary" busy={held} onClick={ask}>
            Retry AI
          </Button>
        </p>
      );
    case "give up":
      return (
        <p className={`mb-4 ${muted}`}>
          The AI was tried as often as it can be for this path version, so its standard text stays
          until the path changes.
        </p>
      );
    case "nothing":
      return null;
  }
}
