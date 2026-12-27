import { useId, useState } from "react";
import { Link } from "react-router";
import { useListGoalTemplates, useListKnownDomains, useSetTargetDomain } from "../../api/generated";
import type { RoadmapOut, TargetSkillOut } from "../../api/generated/model";
import { Button, buttonClass, Form, TextField } from "../../ui";
import { Tag } from "./parts";
import { skillKey } from "./words";

const CARD = "rounded-xl border border-slate-200 bg-white p-6 shadow-sm";

/** What the roadmap is for, and how the goal was understood. */
export function GoalCard({ roadmap, targets }: { roadmap: RoadmapOut; targets: TargetSkillOut[] }) {
  return (
    <section aria-labelledby="goal" className={`${CARD} space-y-4`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <GoalHeading roadmap={roadmap} />
        </div>
        <Link to="/roadmaps/new" className={buttonClass("secondary")}>
          New goal
        </Link>
      </div>
      <TargetDomain roadmap={roadmap} />
      {roadmap.goal_source !== "template" && <Targets roadmap={roadmap} targets={targets} />}
      {roadmap.follow_ups.length > 0 && (
        <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
          {roadmap.follow_ups.map(({ question, answer }) => (
            <div key={question} className="contents">
              <dt className="font-medium text-slate-700">{question}</dt>
              <dd className="min-w-0 wrap-anywhere text-slate-900">{answer}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

export function GoalHeading({ roadmap }: { roadmap: RoadmapOut }) {
  return (
    <>
      <p className="text-xs font-semibold tracking-wide text-slate-500 uppercase">
        Goal · {roadmap.goal_type}
      </p>
      <h2 id="goal" className="text-2xl font-bold wrap-anywhere text-slate-900">
        {roadmap.goal}
      </h2>
    </>
  );
}

/** A goal in the developer's own words shows which skills it was read as. */
function Targets({ roadmap, targets }: { roadmap: RoadmapOut; targets: TargetSkillOut[] }) {
  const byAi = roadmap.goal_source === "ai";
  const templates = useListGoalTemplates({ query: { enabled: !byAi } });
  const template = templates.data?.find(({ id }) => id === roadmap.template_id);
  return (
    <div className="space-y-2">
      <p id="target-skills" className="text-sm font-medium text-slate-700">
        {byAi ? (
          <>
            <Tag look="indigo">Interpreted by AI</Tag> Target skills for your goal:
          </>
        ) : (
          `Matched to the goal template ${template?.name ?? "…"}. Target skills:`
        )}
      </p>
      <ul aria-labelledby="target-skills" className="flex flex-wrap gap-2">
        {targets.map(({ skill, level }) => (
          <li
            key={skillKey(skill)}
            className="rounded-full bg-slate-100 px-2.5 py-1 text-xs wrap-anywhere text-slate-700"
          >
            {skill.label} · {level}
          </li>
        ))}
      </ul>
    </div>
  );
}

function TargetDomain({ roadmap }: { roadmap: RoadmapOut }) {
  const save = useSetTargetDomain();
  const known = useListKnownDomains();
  const knownList = useId();
  // Null: as stored, which can be spelled another way than it was typed.
  const [typed, setTyped] = useState<string | null>(null);
  return (
    <Form
      onSubmit={({ target_domain = "" }) =>
        save.mutate(
          { roadmapId: roadmap.id, data: { target_domain: target_domain.trim() || null } },
          { onSuccess: () => setTyped((now) => (now === target_domain ? null : now)) },
        )
      }
      error={save.error}
      busy={save.isPending}
      className="flex flex-wrap items-end gap-3"
    >
      <TextField
        label="Target domain (optional; blank clears it)"
        name="target_domain"
        list={knownList}
        maxLength={40}
        value={typed ?? roadmap.target_domain ?? ""}
        onChange={({ target }) => setTyped(target.value)}
        placeholder="e.g. fintech"
        autoComplete="off"
      />
      <datalist id={knownList}>
        {known.data?.map((domain) => (
          <option key={domain} value={domain} />
        ))}
      </datalist>
      <Button type="submit" look="secondary">
        Save
      </Button>
    </Form>
  );
}
