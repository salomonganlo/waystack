import { expect, test } from "vitest";
import { counted, day, minute, skillKey, stepKey } from "./words";

test("a date reads the same wherever the browser is", () => {
  expect(day("2026-12-07")).toBe("7 Dec 2026");
  expect(day("2027-09-30")).toBe("30 Sep 2027");
});

test("a moment is told in UTC", () => {
  expect(minute("2026-12-07T09:05:59Z")).toBe("07 Dec 2026 09:05 UTC");
});

test("one is not many", () => {
  expect([0, 1, 2].map((count) => counted(count, "week"))).toEqual([
    "0 weeks",
    "1 week",
    "2 weeks",
  ]);
});

test("a graph skill and a custom skill with the same number are two skills", () => {
  const label = "Any";
  expect(skillKey({ skill_id: 3, custom_skill_id: null, label })).not.toBe(
    skillKey({ skill_id: null, custom_skill_id: 3, label }),
  );
});

test("each step of a path has its own key, which stays when the path is planned again", () => {
  const step = (skill_id: number, target: string) => ({
    skill: { skill_id, custom_skill_id: null, label: "Any" },
    target,
  });
  const keys = (steps: ReturnType<typeof step>[]) => steps.map((one) => stepKey(steps, one));
  const [git, api] = [233, 7];

  const before = keys([step(git, "Intermediate"), step(api, "Beginner"), step(git, "Advanced")]);
  expect(new Set(before).size).toBe(3);

  // The last step gets a higher target, and another place in the path.
  const after = keys([
    step(git, "Intermediate"),
    step(5, "Beginner"),
    step(git, "Expert"),
    step(api, "Beginner"),
  ]);
  expect([after[0], after[3], after[2]]).toEqual(before);
});
