/** What the developer chooses of the skills detected on GitHub. */

import {
  type ChosenSkill,
  type ConfirmedSkill,
  type DetectedSkillOut,
  type Level,
  Outcome,
} from "../../api/generated/model";

/** One detected skill, with what was chosen for it. */
export interface Choice {
  skill: DetectedSkillOut;
  /** Add it; or, for a skill that is in the profile already, use the suggested rating. */
  taken: boolean;
  level: Level;
  years: string;
}

/** New skills arrive ticked; one in the profile keeps its rating until the developer says other. */
export const suggested = (detected: DetectedSkillOut[]): Choice[] =>
  detected.map((skill) => ({
    skill,
    taken: skill.profile_skill === null,
    level: skill.level,
    years: String(skill.years),
  }));

export const chosenSkills = (choices: Choice[]): ChosenSkill[] =>
  choices
    .filter(({ taken }) => taken)
    .map(({ skill: { skill_id, name, profile_skill }, level, years }) => ({
      ...(skill_id === null ? { name } : { skill_id }),
      level,
      years: Number(years),
      replace: profile_skill !== null,
    }));

/** Ticks every new skill, or none when all are. Those in the profile are not its business. */
export function toggleNew(choices: Choice[]): Choice[] {
  const isNew = ({ skill }: Choice) => skill.profile_skill === null;
  const taken = !choices.filter(isNew).every(({ taken }) => taken);
  return choices.map((choice) => (isNew(choice) ? { ...choice, taken } : choice));
}

const skills = (count: number) => `${count} ${count === 1 ? "skill" : "skills"}`;

export function addLabel(choices: Choice[]): string {
  const count = choices.filter(({ taken }) => taken).length;
  return count === 0
    ? "Add the selected skills"
    : `Add the ${count} selected ${count === 1 ? "skill" : "skills"}`;
}

export function outcomeWords(confirmed: ConfirmedSkill[]): string {
  const count = (wanted: Outcome) => confirmed.filter(({ outcome }) => outcome === wanted).length;
  const [added, replaced, kept] = [Outcome.added, Outcome.replaced, Outcome.kept].map(count) as [
    number,
    number,
    number,
  ];
  return [
    added > 0 && `${skills(added)} added to your profile.`,
    replaced > 0 && `${skills(replaced)} updated with the suggested values.`,
    // It was added by hand since the import.
    kept > 0 && `${skills(kept)} already in your profile: your rating stays.`,
  ]
    .filter(Boolean)
    .join(" ");
}
