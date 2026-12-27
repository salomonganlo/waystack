import { expect, test } from "vitest";
import { GoalType, Purpose } from "../../api/generated/model";
import { type AskedGoal, freeTextRoadmap, NO_ANSWERS, templateRoadmap } from "./goal";

const asked = (goal_type: GoalType, asksPurpose = false): AskedGoal => ({
  goal: { template_id: null, name: "Learn Rust", goal_type },
  questions: [
    { text: "Which part?", kind: "short text", options: [] },
    { text: "For whom?", kind: "short text", options: [] },
  ],
  asksPurpose,
});

test("a goal is sent with every question, and blanks as no answer", () => {
  const answers = { ...NO_ANSWERS, hoursPerWeek: "6", followUps: { "For whom?": "My team" } };

  expect(freeTextRoadmap(asked(GoalType.role), answers)).toEqual({
    goal: "Learn Rust",
    goal_type: "role",
    purpose: null,
    hours_per_week: 6,
    target_date: null,
    preferred_format: "hands-on",
    target_domain: null,
    follow_ups: [
      { question: "Which part?", answer: "" },
      { question: "For whom?", answer: "My team" },
    ],
  });
});

test.each([
  [GoalType.role, false, Purpose.job, "fintech"],
  [GoalType.new_stack, true, Purpose.job, "fintech"],
  [GoalType.new_stack, true, Purpose.build, null],
  [GoalType.project, false, Purpose.job, null],
])("a %s (asks purpose: %s, %s) sends the target domain %s", (type, asks, purpose, sent) => {
  const answers = { ...NO_ANSWERS, purpose, targetDomain: " fintech " };

  expect(freeTextRoadmap(asked(type, asks), answers).target_domain).toBe(sent);
});

test("a template's roadmap is asked for by the template's ID, not its words", () => {
  const request = templateRoadmap("python-backend", asked(GoalType.role), NO_ANSWERS);

  expect(request).toMatchObject({ template_id: "python-backend", hours_per_week: 10 });
  expect(request).not.toHaveProperty("goal");
});
