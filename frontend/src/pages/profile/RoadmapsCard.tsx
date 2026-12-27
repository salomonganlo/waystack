import { Link, useNavigate } from "react-router";
import { useActivateRoadmap } from "../../api/generated";
import type { RoadmapOut } from "../../api/generated/model";
import { OneRequest } from "../../oneRequest";
import { Button, Card, ErrorMessage, muted } from "../../ui";

/** Every roadmap of the developer, the latest updated first. */
export function RoadmapsCard({ roadmaps }: { roadmaps: RoadmapOut[] }) {
  const navigate = useNavigate();
  const activate = useActivateRoadmap();
  return (
    <Card title="My roadmaps">
      <ErrorMessage error={activate.error} />
      <OneRequest>
        <ul className="divide-y divide-slate-100">
          {roadmaps.map(({ id, goal, is_active, progress, updated_at }) => (
            <li key={id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="min-w-0">
                <Link
                  to={`/roadmaps/${id}`}
                  className="font-semibold wrap-anywhere text-slate-900 hover:text-indigo-700"
                >
                  {goal}
                </Link>
                {is_active && (
                  <small className="ml-1 rounded bg-indigo-600 px-1.5 py-0.5 text-xs font-semibold text-white">
                    Active
                  </small>
                )}
                <p className={muted}>
                  {progress.done} / {progress.total} steps done
                  {updated_at && ` · updated ${day(updated_at)}`}
                </p>
              </div>
              {!is_active && (
                <Button
                  look="secondary"
                  aria-label={`Switch to this roadmap: ${goal}`}
                  busy={activate.isPending}
                  onClick={() =>
                    activate.mutate(
                      { roadmapId: id },
                      { onSuccess: () => navigate(`/roadmaps/${id}`) },
                    )
                  }
                >
                  Switch to this roadmap
                </Button>
              )}
            </li>
          ))}
        </ul>
      </OneRequest>
    </Card>
  );
}

const day = (moment: string) =>
  new Date(moment).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
