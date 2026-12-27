import { useEffect, useRef, useState } from "react";
import { useConfirmGithubSkills, useDetectGithubSkills } from "../../api/generated";
import type { ChosenSkill, DetectedSkillOut } from "../../api/generated/model";
import { Level } from "../../api/generated/model";
import { Button, Form, fieldClass, labelClass, muted, TextField, Working } from "../../ui";
import {
  addLabel,
  type Choice,
  chosenSkills,
  outcomeWords,
  suggested,
  toggleNew,
} from "./detected";
import { CustomBadge, YEARS, yearsOf } from "./skillParts";

export function GitHubImport() {
  const detect = useDetectGithubSkills();
  const confirm = useConfirmGithubSkills();
  const done = useRef<HTMLParagraphElement>(null);
  const added = confirm.data;
  useEffect(() => {
    if (added) done.current?.focus(); // the button that had it went with the list
  }, [added]);
  return (
    <div className="space-y-4">
      <p className={muted}>
        Enter a public GitHub username to get suggested skills from its public repositories
        (languages, topics, manifest files). Nothing is added until you confirm it.
      </p>
      <Form
        onSubmit={({ username = "" }) => {
          confirm.reset();
          detect.mutate({ data: { username } });
        }}
        error={detect.error}
        busy={detect.isPending || confirm.isPending}
        className="flex flex-wrap items-end gap-3"
      >
        <TextField
          label="GitHub username"
          name="username"
          required
          maxLength={39}
          pattern="[A-Za-z0-9](-?[A-Za-z0-9])*"
          placeholder="e.g. octocat"
          autoComplete="off"
        />
        <Button type="submit">Import</Button>
        {detect.isPending && <Working>Reading public repositories…</Working>}
      </Form>
      {added ? (
        <p
          ref={done}
          role="status"
          tabIndex={-1}
          className="text-sm text-emerald-700 focus:outline-none"
        >
          {outcomeWords(added)}
        </p>
      ) : (
        detect.data && (
          <>
            {detect.data.failure && (
              <p
                role="alert"
                className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
              >
                {detect.data.failure.message}
              </p>
            )}
            {detect.data.detected.length > 0 ? (
              <DetectedSkills
                key={detect.submittedAt}
                detected={detect.data.detected}
                onAdd={(skills) => confirm.mutate({ data: { skills } })}
                busy={confirm.isPending}
                error={confirm.error}
              />
            ) : (
              (detect.data.repos_read > 0 || !detect.data.failure) && (
                <p className={muted} role="status">
                  No skills could be detected from this user's public repositories. You can add your
                  skills by hand.
                </p>
              )
            )}
          </>
        )
      )}
    </div>
  );
}

const NOTHING_SELECTED = new Error(
  "Select at least one skill that is not in your profile yet, or use the suggested values of one that is.",
);

interface DetectedSkillsProps {
  detected: DetectedSkillOut[];
  onAdd: (skills: ChosenSkill[]) => void;
  busy: boolean;
  error: Error | null;
}

function DetectedSkills({ detected, onAdd, busy, error }: DetectedSkillsProps) {
  const [choices, setChoices] = useState(() => suggested(detected));
  const [isEmpty, setIsEmpty] = useState(false);
  const change = (changed: Choice) => {
    setIsEmpty(false);
    setChoices(choices.map((choice) => (choice.skill === changed.skill ? changed : choice)));
  };
  const bar = (
    <div className="flex flex-wrap items-center gap-3">
      <Button type="submit">{addLabel(choices)}</Button>
      <Button look="secondary" busy={busy} onClick={() => setChoices(toggleNew(choices))}>
        Select all / none
      </Button>
      {busy && <Working>Adding your skills…</Working>}
    </div>
  );
  return (
    <>
      <p role="status" className={muted}>
        Untick the skills that are wrong, edit a level or years if needed, then add them. Only the
        ticked skills enter your profile. A skill already in your profile keeps your rating unless
        you pick "Use suggested".
      </p>
      <Form
        onSubmit={() => {
          const chosen = chosenSkills(choices);
          setIsEmpty(chosen.length === 0);
          if (chosen.length > 0) onAdd(chosen);
        }}
        error={isEmpty ? NOTHING_SELECTED : error}
        busy={busy}
        className="space-y-4"
      >
        {bar}
        <ul aria-label="Detected skills" className="divide-y divide-slate-100">
          {choices.map((choice) => (
            <DetectedSkill
              key={choice.skill.skill_id ?? choice.skill.name}
              choice={choice}
              onChange={change}
            />
          ))}
        </ul>
        {bar}
      </Form>
    </>
  );
}

interface DetectedSkillProps {
  choice: Choice;
  onChange: (changed: Choice) => void;
}

function DetectedSkill({ choice, onChange }: DetectedSkillProps) {
  const { skill_id, name, clues, profile_skill: mine } = choice.skill;
  const take = (taken: boolean) => onChange({ ...choice, taken });
  const group = `choice ${skill_id ?? name}`;
  const badges = (
    <span>
      {name}
      {skill_id === null && <CustomBadge />}
      {mine && (
        <small className="ml-1 rounded bg-amber-100 px-1.5 py-0.5 text-xs font-normal text-amber-800">
          already in profile
        </small>
      )}
    </span>
  );
  return (
    <li className="flex flex-col gap-3 py-3">
      {mine ? (
        <p className="font-medium wrap-anywhere text-slate-900">{badges}</p>
      ) : (
        <label className="flex items-center gap-2 font-medium wrap-anywhere text-slate-900">
          <input
            type="checkbox"
            checked={choice.taken}
            onChange={(event) => take(event.target.checked)}
            className="size-4"
          />
          {badges}
        </label>
      )}
      <ul aria-label="Clues" className={`list-disc pl-5 wrap-anywhere ${muted}`}>
        {clues.map(({ repo, signal, detail }) => (
          <li key={`${repo} ${signal} ${detail}`}>
            {repo}: {signal}, {detail}
          </li>
        ))}
      </ul>
      {mine ? (
        <fieldset className="grid gap-3 sm:grid-cols-2">
          <legend className="sr-only">{name}: keep your rating or use the suggested one</legend>
          <div className="space-y-2 rounded-md border border-slate-200 p-3">
            <label className="flex items-center gap-2 text-sm font-medium text-slate-900">
              <input
                type="radio"
                name={group}
                checked={!choice.taken}
                onChange={() => take(false)}
                className="size-4"
              />
              Keep mine
            </label>
            <p className={muted}>
              {mine.level}, {yearsOf(mine.years)}
            </p>
          </div>
          <div className="space-y-2 rounded-md border border-slate-200 p-3">
            <label className="flex items-center gap-2 text-sm font-medium text-slate-900">
              <input
                type="radio"
                name={group}
                checked={choice.taken}
                onChange={() => take(true)}
                className="size-4"
              />
              Use suggested
            </label>
            <SuggestedRating choice={choice} onChange={onChange} />
          </div>
        </fieldset>
      ) : (
        <SuggestedRating choice={choice} onChange={onChange} />
      )}
    </li>
  );
}

function SuggestedRating({ choice, onChange }: DetectedSkillProps) {
  const { name } = choice.skill;
  // The browser checks the fields of a form only: a rating that is not taken belongs to none.
  const form = choice.taken ? undefined : "";
  return (
    <div className="flex flex-wrap items-end gap-3">
      <label className={labelClass}>
        Level
        <select
          form={form}
          aria-label={`Level of ${name}`}
          value={choice.level}
          onChange={(event) => onChange({ ...choice, level: event.target.value as Level })}
          className={fieldClass}
        >
          {Object.values(Level).map((level) => (
            <option key={level}>{level}</option>
          ))}
        </select>
      </label>
      <label className={labelClass}>
        Years
        <input
          {...YEARS}
          form={form}
          aria-label={`Years of ${name}`}
          value={choice.years}
          onChange={(event) => onChange({ ...choice, years: event.target.value })}
          className={`w-24 ${fieldClass}`}
        />
      </label>
    </div>
  );
}
