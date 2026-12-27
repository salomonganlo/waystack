import { Link } from "react-router";
import { useGetSkillMap } from "../../api/generated";
import {
  type HeaderRoadmap,
  type MapSkillOut,
  type SkillMapOut,
  SkillState,
} from "../../api/generated/model";
import { Card, Loaded, muted, Page } from "../../ui";

const STYLES: Record<SkillState, string> = {
  [SkillState.known]: "border-sky-200 bg-sky-50 text-sky-900",
  [SkillState.to_learn]: "border-amber-300 bg-amber-50 text-amber-900",
  [SkillState.done]: "border-emerald-300 bg-emerald-50 text-emerald-900",
  [SkillState.not_needed]: "border-slate-200 bg-white text-slate-500",
};
const LEGEND = {
  [SkillState.known]: "Known",
  [SkillState.to_learn]: "To learn",
  [SkillState.done]: "Done",
  [SkillState.not_needed]: "Not needed",
};
const link = "font-medium text-indigo-700 underline hover:text-indigo-900";
const grid = "grid gap-4 sm:grid-cols-2 lg:grid-cols-3";

/** The skill graph, coloured by where the developer stands (#190). */
export function SkillMapPage() {
  const map = useGetSkillMap();
  return (
    <Page title="Skill map">
      <Loaded query={map}>{(map) => <SkillMap map={map} />}</Loaded>
    </Page>
  );
}

function SkillMap({ map }: { map: SkillMapOut }) {
  const { active_roadmap, counts, trees, rest, custom_skills } = map;
  const isEmpty = counts.known + counts.to_learn + counts.done === 0;
  return (
    <>
      <Card title="Skill map">
        {isEmpty ? (
          <p className="mb-3 text-sm text-slate-700">
            Your map is empty for now.{" "}
            <Link to="/profile" className={link}>
              Add your skills
            </Link>{" "}
            to your skill profile to see where you stand.
          </p>
        ) : (
          <p className={`mb-3 wrap-anywhere ${muted}`}>
            The skill graph by where you stand
            {active_roadmap ? (
              <>
                {" "}
                against your active roadmap,{" "}
                <Link to={`/roadmaps/${active_roadmap.id}`} className={link}>
                  {active_roadmap.goal}
                </Link>
              </>
            ) : (
              ". Choose a goal to see what it needs"
            )}
            .
          </p>
        )}
        <p className="mb-3 font-semibold text-slate-900">
          {counts.known} known · {counts.to_learn} to learn · {counts.done} done
        </p>
        <ul aria-label="Legend" className="flex flex-wrap gap-2 text-xs">
          {Object.values(SkillState).map((state) => (
            <li
              key={state}
              className={`rounded-md border px-2 py-0.5 font-medium ${STYLES[state]}`}
            >
              {LEGEND[state]}
            </li>
          ))}
        </ul>
      </Card>
      {trees.length + custom_skills.length > 0 && (
        <div className={grid}>
          {trees.map((root) => (
            <Tree key={root.skill_id} root={root} roadmap={active_roadmap} />
          ))}
          {custom_skills.length > 0 && (
            <section
              aria-labelledby="outside-graph"
              className="rounded-xl border border-dashed border-slate-300 bg-white p-4 shadow-sm"
            >
              <h3 id="outside-graph" className="mb-2 text-sm font-semibold text-slate-900">
                Outside the graph
              </h3>
              <ul className="space-y-1.5">
                {custom_skills.map(({ skill, ...mark }) => (
                  <li key={skill.custom_skill_id}>
                    <Chip name={skill.label} mark={mark} roadmap={active_roadmap} />
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
      {rest.length > 0 && (
        <details className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <summary className="cursor-pointer font-semibold text-slate-900">
            Rest of the graph{" "}
            <span className={muted}>({rest.length} trees, nothing known or needed)</span>
          </summary>
          <div className={`mt-4 ${grid}`}>
            {rest.map((root) => (
              <Tree key={root.skill_id} root={root} roadmap={active_roadmap} />
            ))}
          </div>
        </details>
      )}
    </>
  );
}

function Tree({ root, roadmap }: { root: MapSkillOut; roadmap: HeaderRoadmap | null }) {
  return (
    <section
      aria-label={root.name}
      className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm"
    >
      <Branch skills={[root]} roadmap={roadmap} className="space-y-1.5" />
    </section>
  );
}

interface BranchProps {
  skills: MapSkillOut[];
  roadmap: HeaderRoadmap | null;
  className: string;
}

function Branch({ skills, roadmap, className }: BranchProps) {
  return (
    <ul className={className}>
      {skills.map((skill) => (
        <li key={skill.skill_id}>
          <Chip name={skill.name} mark={skill} roadmap={roadmap} />
          {skill.children.length > 0 && (
            <Branch
              skills={skill.children}
              roadmap={roadmap}
              className="mt-1.5 space-y-1.5 border-l border-slate-200 pl-3"
            />
          )}
        </li>
      ))}
    </ul>
  );
}

interface ChipProps {
  name: string;
  mark: Pick<MapSkillOut, "state" | "level" | "target_level" | "step">;
  roadmap: HeaderRoadmap | null;
}

function Chip({ name, mark, roadmap }: ChipProps) {
  const { state, level, target_level, step } = mark;
  return (
    <span
      className={`inline-flex max-w-full flex-wrap items-baseline gap-x-1.5 rounded-md border px-2 py-0.5 text-sm ${STYLES[state]}`}
    >
      <span className="min-w-0 font-medium wrap-anywhere">{name}</span>
      {state === SkillState.known && <span className="text-xs">{level}</span>}
      {state === SkillState.to_learn && (
        <>
          <span className="text-xs">
            {level ?? "none"} → {target_level}
          </span>
          {roadmap && (
            <Link
              to={`/roadmaps/${roadmap.id}#step-${step}`}
              className="text-xs font-semibold underline hover:text-amber-700"
            >
              Step {step}
            </Link>
          )}
        </>
      )}
      {state === SkillState.done && <span className="text-xs">{target_level} · done</span>}
    </span>
  );
}
