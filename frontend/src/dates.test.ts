import { expect, test } from "vitest";
import { dayAndMonth, dayOf, monthAndYear, shortDay } from "./dates";

test("a day is written as the current pages write it", () => {
  expect(shortDay("2026-09-07")).toBe("7 Sep 2026");
  expect(dayAndMonth("2027-01-01")).toBe("1 January");
  expect(monthAndYear("2030-01-31")).toBe("January 2030");
});

test("the day of a moment is the one in UTC", () => {
  expect(dayOf("2026-12-31T23:59:59.123456Z")).toBe("31 Dec 2026");
  expect(dayOf("2027-01-01T00:30:00+01:00")).toBe("31 Dec 2026");
});
