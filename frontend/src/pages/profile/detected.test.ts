import { expect, test } from "vitest";
import type { ConfirmedSkill, DetectedSkillOut, Outcome } from "../../api/generated/model";
import { addLabel, chosenSkills, outcomeWords, suggested, toggleNew } from "./detected";

const inProfile = { id: 1, source: "manual", level: "Beginner", years: 1 } as const;
const label = { skill_id: 75, custom_skill_id: null, label: "Python" };
const found = (name: string, more: Partial<DetectedSkillOut> = {}): DetectedSkillOut => ({
  skill_id: null,
  name,
  level: "Intermediate",
  years: 2,
  clues: [],
  profile_skill: null,
  ...more,
});
const python = found("Python", { skill_id: 75, profile_skill: { ...inProfile, skill: label } });

test("new skills arrive ticked, and one in the profile keeps its rating", () => {
  const choices = suggested([python, found("Rust"), found("Git", { skill_id: 233 })]);

  expect(chosenSkills(choices)).toEqual([
    { name: "Rust", level: "Intermediate", years: 2, replace: false },
    { skill_id: 233, level: "Intermediate", years: 2, replace: false },
  ]);
  expect(addLabel(choices)).toBe("Add the 2 selected skills");
});

test("the suggested rating of a skill in the profile is sent to replace it, as edited", () => {
  const choices = suggested([python]).map((choice) => ({ ...choice, taken: true, years: "7" }));

  expect(chosenSkills(choices)).toEqual([
    { skill_id: 75, level: "Intermediate", years: 7, replace: true },
  ]);
  expect(addLabel(choices)).toBe("Add the 1 selected skill");
});

test("select all / none ticks the new skills only", () => {
  const all = suggested([python, found("Rust"), found("Zig")]);
  const taken = (choices: typeof all) => choices.map((choice) => choice.taken);

  const none = toggleNew(all);
  expect(taken(none)).toEqual([false, false, false]);
  expect(addLabel(none)).toBe("Add the selected skills");
  expect(taken(toggleNew(none))).toEqual([false, true, true]);
});

test("it says what became of the chosen skills", () => {
  const confirmed = (...outcomes: Outcome[]): ConfirmedSkill[] =>
    outcomes.map((outcome) => ({ outcome, profile_skill: { ...inProfile, skill: label } }));

  expect(outcomeWords(confirmed("added", "added", "replaced"))).toBe(
    "2 skills added to your profile. 1 skill updated with the suggested values.",
  );
  expect(outcomeWords(confirmed("replaced"))).toBe("1 skill updated with the suggested values.");
  expect(outcomeWords(confirmed("kept"))).toBe(
    "1 skill already in your profile: your rating stays.",
  );
});
