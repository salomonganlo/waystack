import { expect, test } from "vitest";
import { counted, day, minute, skillKey } from "./words";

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
