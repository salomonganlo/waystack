import { useState } from "react";
import { useSearchSkills } from "../../api/generated";
import { type GapItemOut, type GapOut, Level } from "../../api/generated/model";
import { OneRequest } from "../../oneRequest";
import { Button, Card, ErrorMessage, Form, muted, SelectField, TextField, Working } from "../../ui";
import type { GapChanges } from "./gapChanges";
import { Aside, Tag } from "./parts";
import { counted, skillKey } from "./words";

const CELL = "py-2 pr-4";
const HEAD = "border-b border-slate-200 text-xs tracking-wide text-slate-500 uppercase";

/** The skills to learn, those known already, and the developer's own changes to them. */
export function GapCards({ gap, changes }: { gap: GapOut; changes: GapChanges }) {
  return (
    <OneRequest>
      <ToLearn items={gap.items} changes={changes} />
      <Covered items={gap.covered} />
      <Card id="excluded" title="Excluded by you">
        {gap.excluded.length > 0 ? (
          <ul className="flex flex-wrap gap-2">
            {gap.excluded.map((skill) => (
              <li
                key={skillKey(skill)}
                className="rounded-full bg-slate-100 px-3 py-1 text-sm wrap-anywhere text-slate-700 line-through decoration-slate-400"
              >
                {skill.label}
              </li>
            ))}
          </ul>
        ) : (
          <p className={muted}>Nothing excluded. Exclude a gap item you don't want or need.</p>
        )}
      </Card>
      <Card id="adjustments" title="Your adjustments">
        <Adjustments gap={gap} changes={changes} />
        <AddSkill changes={changes} />
      </Card>
    </OneRequest>
  );
}

function Skill({ item }: { item: GapItemOut }) {
  return (
    <>
      <span className="wrap-anywhere">{item.skill.label}</span>{" "}
      {item.mandatory ? (
        <Tag look="indigo" title="Waystack adds this skill to every goal">
          always part of the path · capped at Beginner
        </Tag>
      ) : item.implied ? (
        <Tag
          look="amber"
          title="A parent in the skill graph, needed at Beginner to learn the skills built on it"
        >
          implied skill
        </Tag>
      ) : (
        <Tag look="indigo">target skill</Tag>
      )}{" "}
      {item.skill.skill_id === null && <Tag title="Not in the skill graph">custom skill</Tag>}
    </>
  );
}

function ToLearn({ items, changes }: { items: GapItemOut[]; changes: GapChanges }) {
  const mandatory = items.filter((item) => item.mandatory);
  return (
    <Card
      id="gap"
      title={
        <>
          Gap <Aside>{counted(items.length, "skill")} to learn</Aside>
        </>
      }
    >
      {items.length === 0 ? (
        <p className={muted}>Nothing to learn: your skill profile already covers this goal.</p>
      ) : (
        <div className="relative overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className={HEAD}>
              <tr>
                <th className={CELL}>Skill</th>
                <th className={CELL}>Current level</th>
                <th className={CELL}>Target level</th>
                <th className={CELL}>Gap</th>
                <th className="py-2">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {items.map((item) => (
                <tr key={skillKey(item.skill)}>
                  <td className={`${CELL} min-w-40 font-medium text-slate-900`}>
                    <Skill item={item} />
                  </td>
                  <td className={`${CELL} ${item.current_level ? "" : "text-slate-500"}`}>
                    {item.current_level ?? "none"}
                  </td>
                  <td className={CELL}>{item.target_level}</td>
                  <td className={CELL}>{item.kind}</td>
                  <td className="py-2 text-right">
                    {!item.mandatory && (
                      <Button
                        look="secondary"
                        aria-label={`Exclude ${item.skill.label}`}
                        title="Leave this skill out of the gap"
                        busy={changes.pending}
                        onClick={() => changes.exclude(item.skill)}
                      >
                        Exclude
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {mandatory.map(({ skill }) => (
        <p key={skillKey(skill)} className={`mt-4 ${muted}`}>
          {skill.label} is always part of the path: it can't be excluded.
        </p>
      ))}
    </Card>
  );
}

function Covered({ items }: { items: GapItemOut[] }) {
  return (
    <Card id="covered" title="Already covered">
      {items.length === 0 ? (
        <p className={muted}>
          None of the goal's skills are in your profile at the target level yet.
        </p>
      ) : (
        <table className="w-full text-left text-sm">
          <thead className={HEAD}>
            <tr>
              <th className={CELL}>Skill</th>
              <th className={CELL}>Current level</th>
              <th className="py-2">Target level</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {items.map((item) => (
              <tr key={skillKey(item.skill)}>
                <td className={`${CELL} font-medium text-slate-900`}>
                  <Skill item={item} />
                </td>
                <td className={CELL}>{item.current_level}</td>
                <td className="py-2">{item.target_level}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

function Adjustments({ gap, changes }: { gap: GapOut; changes: GapChanges }) {
  if (gap.adjustments.length === 0) {
    return (
      <p className={`mb-6 ${muted}`}>
        No adjustments yet: the gap is exactly what the goal asks for.
      </p>
    );
  }
  return (
    <ul className="mb-6 divide-y divide-slate-100">
      {gap.adjustments.map(({ id, kind, skill, level, capped }) => (
        <li key={id} className="flex items-center justify-between gap-4 py-2 text-sm">
          <span className="min-w-0 wrap-anywhere">
            {kind === "add" ? "Added " : "Excluded "}
            <strong className="font-medium text-slate-900">{skill.label}</strong>
            {level && ` at ${level}`}
            {capped && " (counts at Beginner)"}
          </span>
          <Button
            look="secondary"
            aria-label={`Undo ${skill.label}`}
            busy={changes.pending}
            onClick={() => changes.undo(id)}
          >
            Undo
          </Button>
        </li>
      ))}
    </ul>
  );
}

function AddSkill({ changes }: { changes: GapChanges }) {
  const skills = useSearchSkills();
  const [typed, setTyped] = useState("");
  return (
    <>
      <Form
        onSubmit={({ name = "", level }) =>
          changes.add(name, level as Level, () => setTyped((now) => (now === name ? "" : now)))
        }
        error={changes.addError}
        busy={changes.pending}
        className="flex flex-wrap items-end gap-3"
      >
        <TextField
          label="Add a skill to the gap"
          name="name"
          value={typed}
          onChange={({ target }) => setTyped(target.value)}
          required
          maxLength={60}
          list="gap-skill-names"
          placeholder="e.g. Next.js or Rust"
          autoComplete="off"
        />
        <SelectField label="Target level" name="level" options={Object.values(Level)} required />
        <Button type="submit">Add to gap</Button>
      </Form>
      <datalist id="gap-skill-names">
        {skills.data?.map(({ skill_id, label }) => (
          // The API knows a skill by its own name, the last of its label.
          <option key={skill_id} value={label.split(" › ").at(-1)} />
        ))}
      </datalist>
      <div className="mt-4">
        {changes.pending ? (
          <Working>Updating your path…</Working>
        ) : (
          <ErrorMessage error={changes.error} />
        )}
      </div>
      <p className={`mt-2 ${muted}`}>
        A name from the skill graph adds that skill with its parents; any other name adds a custom
        skill.
      </p>
    </>
  );
}
