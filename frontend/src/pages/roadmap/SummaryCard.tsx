import { Link } from "react-router";
import type { DeadlineOut, PathOut, RoadmapOut } from "../../api/generated/model";
import { orderOf } from "./Market";
import { DeadlineStatus } from "./parts";

const JUMP = "rounded px-2 py-1 font-medium text-indigo-700 hover:bg-indigo-50";

interface SummaryCardProps {
  roadmap: RoadmapOut;
  path: PathOut;
  deadline: DeadlineOut;
}

/** Where the developer stands, and the way to each card below. */
export function SummaryCard({ roadmap, path, deadline }: SummaryCardProps) {
  const order = orderOf(roadmap);
  const { done, total } = path.progress;
  const next = path.steps.find(({ id }) => id === path.next_step_id);
  return (
    <section
      aria-label="Summary"
      className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
    >
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-slate-700">
        <span>
          Progress{" "}
          <strong className="font-semibold text-slate-900">
            {done} / {total}
          </strong>
        </span>
        {next ? (
          <Link
            to="#next-step"
            className="min-w-0 font-medium wrap-anywhere text-indigo-700 underline hover:text-indigo-900"
          >
            Next step: {next.skill.label}
          </Link>
        ) : (
          <span>No next step: every step is done.</span>
        )}
        <DeadlineStatus path={path} deadline={deadline} />
      </div>
      <nav aria-label="Sections" className="mt-3 flex flex-wrap gap-1 text-sm">
        <Link to="#gap" className={JUMP}>
          Gap
        </Link>
        <Link to="#path" className={JUMP}>
          Path
        </Link>
        {order && (
          <Link to={`#${order.id}`} className={JUMP}>
            {order.name}
          </Link>
        )}
        {path.version > 1 && (
          <Link to="#version-history" className={JUMP}>
            History
          </Link>
        )}
      </nav>
    </section>
  );
}
