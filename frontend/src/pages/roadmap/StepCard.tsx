import type { ReactNode } from "react";
import type { StepOut } from "../../api/generated/model";
import { StepStatusTag, Tag } from "./parts";
import { Attempts, EvidenceForm, StepRefusal } from "./StepEvidence";
import type { StepWork } from "./stepWork";
import type { Expect } from "./whatChangedPlace";
import { counted } from "./words";

interface StepCardProps {
  roadmapId: number;
  step: StepOut;
  /** What the page knows it by, in each path version. */
  stepKey: string;
  work: StepWork;
  isNext: boolean;
  isLate: boolean;
  isOpen: boolean;
  /** Undefined: back to how a step is by itself, only the next one open. */
  onToggle: (stepKey: string, open: boolean | undefined) => void;
  expect: Expect;
}

/** One step, folded to its summary line unless it is the next one. It is the same element in each
 * state and for each path version, so the keyboard's place in it stays when a re-plan makes it the
 * next step or moves it. */
export function StepCard({
  roadmapId,
  step,
  stepKey,
  work,
  isNext,
  isLate,
  isOpen,
  onToggle,
  expect,
}: StepCardProps) {
  const { refusal } = work;
  const look = isNext
    ? "border-indigo-300 bg-indigo-50 ring-2 ring-indigo-200"
    : step.status === "pending"
      ? "border-slate-200"
      : "border-emerald-200 bg-emerald-50/40";
  return (
    <li
      id={isNext ? "next-step" : undefined}
      className={`scroll-mt-4 rounded-lg border p-4 ${look}`}
    >
      <details
        open={isOpen}
        onToggle={({ currentTarget }) => {
          // It also comes after a change of `open` itself: only the developer's own click counts.
          if (currentTarget.open !== isOpen) onToggle(stepKey, currentTarget.open);
        }}
        className="group"
      >
        <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-2 [&::-webkit-details-marker]:hidden">
          <h3
            id={`step-${step.position}`}
            className="min-w-0 scroll-mt-4 font-semibold wrap-anywhere text-slate-900"
          >
            <span
              aria-hidden="true"
              className="mr-1 inline-block text-slate-400 transition-transform group-open:rotate-90"
            >
              ▸
            </span>
            {step.position}. {step.skill.label} {isNext && <Tag look="strong">Next step</Tag>}{" "}
            {isLate && <Tag look="red">after the deadline</Tag>}{" "}
            <StepStatusTag step={step} next={isNext} />
          </h3>
          <span className="text-sm text-slate-600">
            {step.current_level ?? "none"} → {step.target_level} · {step.estimate_hours} h · about{" "}
            {counted(step.estimate_weeks, "week")}
          </span>
        </summary>
        <div className="mt-3">
          <StepText step={step} />
          {step.status === "pending" && (
            <EvidenceForm
              roadmapId={roadmapId}
              step={step}
              stepKey={stepKey}
              work={work}
              isNext={isNext}
              expect={expect}
              onCompleted={() => onToggle(stepKey, undefined)}
            />
          )}
          {isOpen && <Attempts roadmapId={roadmapId} step={step} />}
        </div>
      </details>
      {refusal?.step === stepKey && <StepRefusal text={refusal.text} />}
    </li>
  );
}

function StepText({ step }: { step: StepOut }) {
  return (
    <>
      <p className="mb-2 text-xs font-medium wrap-anywhere text-indigo-700">
        Why now: {step.why_now}
      </p>
      {step.text_source === "ai" && (
        <p className="mb-1">
          <Tag look="indigo">Written by AI for you</Tag>
        </p>
      )}
      <dl className="space-y-1 text-sm wrap-anywhere">
        <Fact name="Learning objective">{step.objective}</Fact>
        <Fact name="Checkpoint">{step.checkpoint}</Fact>
        <Fact name="AI pairing tip">{step.ai_pairing_tip}</Fact>
        <Fact name="Resources">
          {step.resources.map(({ title, url }, index) => (
            <span key={url}>
              {index > 0 && ", "}
              <a
                href={url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-indigo-700 underline hover:text-indigo-900"
              >
                {title}
              </a>
            </span>
          ))}
        </Fact>
      </dl>
    </>
  );
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt className="inline font-medium text-slate-900">{name}:</dt>{" "}
      <dd className="inline">{children}</dd>
    </div>
  );
}
