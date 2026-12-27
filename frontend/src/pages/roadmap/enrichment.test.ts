import { expect, test } from "vitest";
import { nextMove } from "./enrichment";

test("the AI is asked by itself for a path version that still needs its text", () => {
  expect(nextMove("open", { asked: false, asking: false })).toBe("ask");
});

test("a version that was asked for is not asked for again by itself: a button offers it", () => {
  expect(nextMove("open", { asked: true, asking: true })).toBe("wait");
  expect(nextMove("open", { asked: true, asking: false })).toBe("offer");
});

test("nobody asks while a request for this or an earlier version runs", () => {
  expect(nextMove("open", { asked: false, asking: true })).toBe("wait");
  expect(nextMove("running", { asked: false, asking: false })).toBe("wait");
});

test("a version that is written, or out of attempts, asks nothing", () => {
  expect(nextMove("done", { asked: false, asking: false })).toBe("nothing");
  expect(nextMove("used up", { asked: false, asking: false })).toBe("give up");
});
