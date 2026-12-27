import { expect, test } from "vitest";
import { dayAndMonth, monthAndYear, shortDay } from "./dates";

test("a day is written as the current pages write it", () => {
  expect(shortDay("2026-09-07")).toBe("7 Sep 2026");
  expect(dayAndMonth("2027-01-01")).toBe("1 January");
  expect(monthAndYear("2030-01-31")).toBe("January 2030");
});
