import { Link, useParams } from "react-router";
import { useGetPath, useGetPathVersion, useGetRoadmap } from "../../api/generated";
import type { PathVersionOut, RoadmapOut } from "../../api/generated/model";
import { Card, Loaded, muted, Page } from "../../ui";
import { NotFound } from "../NotFound";
import { GoalHeading } from "./GoalCard";
import { StepStatusTag, Tag } from "./parts";
import { WhatChanged } from "./WhatChanged";
import { minute, stepKey } from "./words";

const LINK = "font-medium text-indigo-700 hover:text-indigo-900";

export function VersionPage() {
  const { roadmapId = "", number = "" } = useParams();
  if (!/^\d+$/.test(roadmapId) || !/^\d+$/.test(number)) return <NotFound />;
  return <OneVersion roadmapId={Number(roadmapId)} number={Number(number)} />;
}

/** One path version as it was, read-only. */
function OneVersion({ roadmapId, number }: { roadmapId: number; number: number }) {
  const roadmap = useGetRoadmap(roadmapId);
  const version = useGetPathVersion(roadmapId, number);
  const current = useGetPath(roadmapId);
  return (
    <Page title={`${roadmap.data?.goal ?? "Roadmap"} · version ${number}`}>
      <Loaded query={roadmap}>
        {(roadmap) => (
          <Loaded query={version}>
            {(version) => (
              <Version roadmap={roadmap} version={version} latest={current.data?.version} />
            )}
          </Loaded>
        )}
      </Loaded>
    </Page>
  );
}

interface VersionProps {
  roadmap: RoadmapOut;
  version: PathVersionOut;
  latest: number | undefined;
}

function Version({ roadmap, version, latest = version.version }: VersionProps) {
  const page = `/roadmaps/${roadmap.id}`;
  const number = version.version;
  return (
    <>
      <section
        aria-labelledby="goal"
        className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
      >
        <GoalHeading roadmap={roadmap} />
        <nav aria-label="Path versions" className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm">
          {number > 1 && (
            <Link to={`${page}/versions/${number - 1}`} className={LINK}>
              ← Version {number - 1}
            </Link>
          )}
          {number < latest && (
            <Link to={`${page}/versions/${number + 1}`} className={LINK}>
              Version {number + 1} →
            </Link>
          )}
          <Link to={page} className={LINK}>
            Current path
          </Link>
          <Link to="/profile" className={LINK}>
            Skill profile
          </Link>
        </nav>
        <p className={`mt-2 ${muted}`}>
          Path version {number}, made {minute(version.created_at)} · <Tag>Read-only</Tag>
        </p>
      </section>
      <WhatChanged path={version} />
      <Card title="Steps">
        {version.steps.length === 0 ? (
          <p className={muted}>No steps in this version.</p>
        ) : (
          <ol className="divide-y divide-slate-100 text-sm">
            {version.steps.map((step) => (
              <li
                key={stepKey(version.steps, step)}
                className="flex flex-wrap items-baseline justify-between gap-2 py-2"
              >
                <span className="min-w-0 font-medium wrap-anywhere text-slate-900">
                  {step.position}. {step.skill.label} <StepStatusTag step={step} />
                </span>
                <span className={muted}>
                  {step.current_level ?? "none"} → {step.target_level} · {step.estimate_hours} h
                </span>
              </li>
            ))}
          </ol>
        )}
      </Card>
    </>
  );
}
