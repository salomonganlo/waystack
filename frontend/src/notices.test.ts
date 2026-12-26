import { expect, test } from "vitest";
import type { ModelSwitchOut } from "./api/generated/model";
import { aiNotice } from "./notices";

const SWITCH: ModelSwitchOut = {
  first: { name: "a:one", label: "A · one" },
  reason: "it timed out",
  answered_by: { name: "b:two", label: "B · two" },
  message: "B · two answered.",
};

test("an answer that went as usual needs no notice", () => {
  expect(aiNotice({ ai_unavailable: null, model_switch: null })).toBeNull();
});

test("a fallback says so, with the reason when it is known", () => {
  const title = "AI is unavailable right now — showing a standard result.";

  expect(aiNotice({ ai_unavailable: { reason: "it timed out" } })).toMatchObject({
    tone: "warning",
    title,
    text: "Reason: it timed out.",
  });
  expect(aiNotice({ ai_unavailable: { reason: null } })).toMatchObject({ title, text: "" });
});

test("another model than the preferred one is named, but a fallback matters more", () => {
  expect(aiNotice({ model_switch: SWITCH })).toMatchObject({
    tone: "info",
    text: "B · two answered.",
  });
  expect(aiNotice({ model_switch: SWITCH, ai_unavailable: { reason: null } })?.tone).toBe(
    "warning",
  );
});
