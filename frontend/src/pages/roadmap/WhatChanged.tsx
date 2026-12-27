import type { Ref } from "react";
import type { ChangeOut, PathVersionOut, StepOut } from "../../api/generated/model";
import { Card } from "../../ui";
import { Aside } from "./parts";
import { stepKey } from "./words";

const KINDS: Record<ChangeOut["kind"], string> = {
  kept: "bg-slate-100 text-slate-700",
  added: "bg-emerald-50 text-emerald-800",
  dropped: "bg-red-50 text-red-800",
};

interface WhatChangedProps {
  path: PathVersionOut;
  /** The step to do next; `undefined` for an old version, which has none to show. */
  next?: StepOut | null;
  ref?: Ref<HTMLDivElement>;
}

/** What the last re-plan did to each step, and why. */
export function WhatChanged({ path, next, ref }: WhatChangedProps) {
  if (path.changes.length === 0) return null;
  return (
    // The keyboard's place after a change whose own button is gone.
    <div ref={ref} tabIndex={-1} className="focus:outline-none">
      <Card
        id="what-changed"
        title={
          <>
            What changed{" "}
            <Aside>
              version {path.version - 1} → {path.version}
            </Aside>
          </>
        }
      >
        {path.summary && (
          <p className="mb-3 rounded-md bg-indigo-50 px-3 py-2 text-sm wrap-anywhere text-indigo-900">
            <span className="mr-1 rounded bg-indigo-600 px-1.5 py-0.5 text-xs font-semibold text-white">
              AI summary
            </span>{" "}
            {path.summary}
          </p>
        )}
        <ul className="divide-y divide-slate-100 text-sm">
          {path.changes.map((change) => (
            <li
              key={stepKey(path.changes, change)}
              className="flex flex-wrap items-baseline gap-2 py-1.5"
            >
              <span className={`rounded px-1.5 py-0.5 text-xs font-semibold ${KINDS[change.kind]}`}>
                {change.kind}
              </span>
              <span
                className={`min-w-0 font-medium wrap-anywhere text-slate-900 ${
                  change.kind === "dropped" ? "line-through decoration-slate-400" : ""
                }`}
              >
                {change.skill.label}
              </span>
              <span className="text-slate-500">
                · {change.target_level} · {change.reason}
              </span>
            </li>
          ))}
        </ul>
        {next !== undefined && (
          <p className="mt-4 text-sm wrap-anywhere text-slate-700">
            {next ? (
              <>
                Next step:{" "}
                <strong className="font-semibold text-slate-900">{next.skill.label}</strong>
              </>
            ) : (
              "No next step: every step is done."
            )}
          </p>
        )}
      </Card>
    </div>
  );
}
