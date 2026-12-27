/** Small parts that several cards of the roadmap pages show. */

import type { ReactNode } from "react";
import type { DeadlineOut, PathOut, StepOut } from "../../api/generated/model";
import { muted } from "../../ui";
import { day } from "./words";

const TAGS = {
  indigo: "bg-indigo-50 text-indigo-700",
  strong: "bg-indigo-600 font-semibold text-white",
  amber: "bg-amber-100 text-amber-800",
  slate: "bg-slate-100 text-slate-700",
  red: "bg-red-50 font-medium text-red-800",
  green: "bg-emerald-50 font-medium text-emerald-800",
  done: "bg-emerald-600 font-semibold text-white",
};

export function Tag({
  look = "slate",
  title,
  children,
}: {
  look?: keyof typeof TAGS;
  title?: string;
  children: ReactNode;
}) {
  return (
    <small title={title} className={`rounded px-1.5 py-0.5 text-xs ${TAGS[look]}`}>
      {children}
    </small>
  );
}

/** The lighter part of a card's title. */
export function Aside({ children }: { children: ReactNode }) {
  return <span className={`font-normal ${muted}`}>· {children}</span>;
}

/** `next`: the step is marked as the next one, which says enough. */
export function StepStatusTag({ step, next = false }: { step: StepOut; next?: boolean }) {
  if (step.status === "done") return <Tag look="done">Done</Tag>;
  if (step.status === "done_self_reported") {
    return (
      <Tag look="green" title="Marked done by you, without a review">
        Done · self-reported
      </Tag>
    );
  }
  return next ? null : <Tag>To do</Tag>;
}

/** Whether the path ends by the learning deadline, else by the target date. */
export function DeadlineStatus({ path, deadline }: { path: PathOut; deadline: DeadlineOut }) {
  const { on_track } = path.forecast;
  if (on_track === null || path.learning_deadline === null) {
    return <span className={muted}>No target date</span>;
  }
  const due = `your ${deadline.runway ? "learning deadline" : "target date"} (${day(path.learning_deadline)})`;
  return (
    <span
      className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
        on_track ? "bg-emerald-50 text-emerald-800" : "bg-red-50 text-red-800"
      }`}
    >
      {on_track ? `On track for ${due}` : `Behind ${due}`}
    </span>
  );
}
