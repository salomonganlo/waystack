import { useId, useRef, useState } from "react";
import {
  useAddProfileCustomSkill,
  useAddProfileSkill,
  useRateProfileSkill,
  useRemoveProfileSkill,
  useSearchSkills,
} from "../../api/generated";
import { Level, type ProfileSkillOut, type Rating } from "../../api/generated/model";
import {
  Button,
  Card,
  ErrorMessage,
  Form,
  fieldClass,
  Loaded,
  labelClass,
  muted,
  SelectField,
  TextField,
  useRefusal,
} from "../../ui";
import { GitHubImport } from "./GitHubImport";
import { CustomBadge, YEARS, yearsOf } from "./skillParts";

const LEVELS = Object.values(Level);
const subheading = "mb-4 text-lg font-semibold text-slate-900";

export function SkillsCard({ title, skills }: { title: string; skills: ProfileSkillOut[] }) {
  return (
    <Card title={title}>
      <div className="space-y-6">
        <SkillList skills={skills} />
        <section className="border-t border-slate-200 pt-6">
          <h3 className={subheading}>Import from GitHub</h3>
          <GitHubImport />
        </section>
        <div className="grid gap-8 border-t border-slate-200 pt-6 md:grid-cols-2">
          <section className="min-w-0">
            <h3 className={subheading}>Add a skill from the skill graph</h3>
            <AddGraphSkill />
          </section>
          <section className="min-w-0">
            <h3 className={subheading}>Add a custom skill</h3>
            <AddCustomSkill />
          </section>
        </div>
      </div>
    </Card>
  );
}

// --- The skills in the profile --------------------------------------------------------------

const COLUMNS = "sm:grid-cols-[minmax(0,1fr)_9rem_6rem_4rem_10rem]";

function SkillList({ skills }: { skills: ProfileSkillOut[] }) {
  const list = useRef<HTMLElement>(null);
  const remove = useRemoveProfileSkill();
  const [said, setSaid] = useState("");
  return (
    <section ref={list} tabIndex={-1} aria-label="Your skills" className="focus:outline-none">
      <ErrorMessage error={remove.error} />
      {skills.length === 0 ? (
        <p className={muted}>No skills yet. Add your first one below.</p>
      ) : (
        <>
          <div
            aria-hidden="true"
            className={`hidden gap-4 border-b border-slate-200 py-2 text-xs tracking-wide text-slate-500 uppercase sm:grid ${COLUMNS}`}
          >
            <span>Skill</span>
            <span>Level</span>
            <span>Years</span>
            <span>Source</span>
          </div>
          <ul className="divide-y divide-slate-100">
            {skills.map((skill) => (
              <SkillRow
                key={skill.id}
                skill={skill}
                isRemoving={remove.isPending}
                onSaved={() => setSaid(`${skill.skill.label} saved.`)}
                onRemove={() =>
                  remove.mutate(
                    { profileSkillId: skill.id },
                    {
                      onSuccess: () => {
                        setSaid(`${skill.skill.label} removed.`);
                        list.current?.focus(); // the button that had it is gone
                      },
                    },
                  )
                }
              />
            ))}
          </ul>
        </>
      )}
      <Said>{said}</Said>
    </section>
  );
}

interface SkillRowProps {
  skill: ProfileSkillOut;
  isRemoving: boolean;
  onSaved: () => void;
  onRemove: () => void;
}

function SkillRow({ skill, isRemoving, onSaved, onRemove }: SkillRowProps) {
  const { id, level, years, source } = skill;
  const { label, custom_skill_id } = skill.skill;
  const rate = useRateProfileSkill();
  const [stored, setStored] = useState({ level, years });
  const [typed, setTyped] = useState({ level, years: String(years) });
  if (stored.level !== level || stored.years !== years) {
    // Waystack has another rating now: saved here, or changed below or by an import.
    setStored({ level, years });
    setTyped({ level, years: String(years) });
  }
  return (
    <li className="py-3 sm:py-2">
      <Form
        onSubmit={() =>
          rate.mutate(
            { profileSkillId: id, data: { level: typed.level, years: Number(typed.years) } },
            { onSuccess: onSaved },
          )
        }
        error={rate.error}
        busy={rate.isPending}
        className={`flex flex-wrap items-center gap-x-4 gap-y-2 text-sm sm:grid ${COLUMNS}`}
      >
        <span className="basis-full font-medium wrap-anywhere text-slate-900">
          {label}
          {custom_skill_id !== null && <CustomBadge />}
        </span>
        <select
          name="level"
          aria-label={`Level of ${label}`}
          value={typed.level}
          onChange={(event) => setTyped({ ...typed, level: event.target.value as Level })}
          className={fieldClass}
        >
          {LEVELS.map((level) => (
            <option key={level}>{level}</option>
          ))}
        </select>
        <input
          name="years"
          {...YEARS}
          aria-label={`Years of ${label}`}
          value={typed.years}
          onChange={(event) => setTyped({ ...typed, years: event.target.value })}
          className={`w-24 ${fieldClass}`}
        />
        <span className="text-slate-500">
          <span className="sr-only">Source: </span>
          {source}
        </span>
        <span className="flex gap-1">
          <Button type="submit" look="secondary" aria-label={`Save ${label}`}>
            Save
          </Button>
          <Button look="danger" aria-label={`Remove ${label}`} busy={isRemoving} onClick={onRemove}>
            Remove
          </Button>
        </span>
      </Form>
    </li>
  );
}

/** What a change did, for the eye and the screen reader: always there, so that it is said. */
function Said({ children }: { children: string }) {
  return (
    <p role="status" className="mt-3 text-sm text-emerald-700 empty:sr-only">
      {children}
    </p>
  );
}

// --- Adding one -----------------------------------------------------------------------------

function RatingFields() {
  return (
    <>
      <SelectField label="Level" name="level" options={LEVELS} />
      <TextField label="Years of experience" name="years" {...YEARS} defaultValue={1} />
    </>
  );
}

const ratingOf = ({ level, years }: Record<string, string>): Rating => ({
  level: level as Level,
  years: Number(years),
});

const added = (skill?: ProfileSkillOut) =>
  skill ? `${skill.skill.label} is in your profile: ${skill.level}, ${yearsOf(skill.years)}.` : "";

function AddGraphSkill() {
  const add = useAddProfileSkill();
  return (
    <Form
      onSubmit={(values) =>
        add.mutate({ data: { skill_id: Number(values.skill_id), ...ratingOf(values) } })
      }
      error={add.error}
      busy={add.isPending}
      className="flex flex-col gap-4"
    >
      <PickSkill />
      <RatingFields />
      <div>
        <Button type="submit">Add skill</Button>
        <Said>{added(add.data)}</Said>
      </div>
    </Form>
  );
}

/** A list that stays open, filtered by what is typed above it. */
function PickSkill() {
  const [search, setSearch] = useState("");
  const skills = useSearchSkills();
  const list = useId();
  const refusal = useRefusal("skill_id");
  const words = search.trim().toLowerCase();
  return (
    <>
      <label className={labelClass}>
        Search
        <input
          type="search"
          placeholder="e.g. Next.js"
          autoComplete="off"
          aria-controls={skills.data && list}
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") event.preventDefault(); // it only filters
          }}
          className={fieldClass}
        />
      </label>
      <Loaded query={skills}>
        {(skills) => (
          <select
            id={list}
            name="skill_id"
            size={8}
            required
            aria-label="Skill"
            {...refusal}
            className={`w-full ${fieldClass}`}
          >
            {skills
              .filter(({ label }) => label.toLowerCase().includes(words))
              .map(({ skill_id, label }) => (
                <option key={skill_id} value={skill_id}>
                  {label}
                </option>
              ))}
          </select>
        )}
      </Loaded>
    </>
  );
}

function AddCustomSkill() {
  const add = useAddProfileCustomSkill();
  return (
    <>
      <p className={`mb-4 ${muted}`}>
        For a skill that is not in the skill graph, e.g. Rust or Elixir.
      </p>
      <Form
        onSubmit={(values) =>
          add.mutate({ data: { name: values.name ?? "", ...ratingOf(values) } })
        }
        error={add.error}
        busy={add.isPending}
        className="flex flex-col gap-4"
      >
        <TextField label="Name" name="name" required maxLength={60} placeholder="e.g. Rust" />
        <RatingFields />
        <div>
          <Button type="submit">Add custom skill</Button>
          <Said>{added(add.data)}</Said>
        </div>
      </Form>
    </>
  );
}
