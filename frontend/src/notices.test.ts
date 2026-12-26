import { expect, test } from "vitest";
import type { ModelSwitchOut } from "./api/generated/model";
import { aiNotice, type Notice, slotReducer } from "./notices";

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

const SAVED: Notice = { tone: "info", text: "Saved." };
const LATE: Notice = { tone: "error", text: "That failed." };
const profile = { page: "/profile", visit: 1, kept: null };

test("a notice shows on its page and is dropped by opening another", () => {
  const shown = slotReducer(profile, { type: "notified", notice: SAVED, from: 1 });
  expect(shown.kept).toEqual({ notice: SAVED, page: "/profile" });

  expect(slotReducer(shown, { type: "opened", page: "/account" }).kept).toBeNull();
});

test("a notice for the page to open next is still there on arrival", () => {
  const sent = slotReducer(profile, {
    type: "notified",
    notice: SAVED,
    page: "/roadmaps/3",
    from: 1,
  });

  const arrived = slotReducer(sent, { type: "opened", page: "/roadmaps/3" });

  expect(arrived.kept?.notice).toBe(SAVED);
});

test.each([LATE, null])("a late notice of a page that was left changes nothing (%#)", (late) => {
  const account = slotReducer(profile, { type: "opened", page: "/account" });
  const shown = slotReducer(account, { type: "notified", notice: SAVED, from: account.visit });

  const after = slotReducer(shown, { type: "notified", notice: late, from: profile.visit });

  expect(after).toBe(shown);
});

test("a late notice does not show on a later visit to its page either", () => {
  const away = slotReducer(profile, { type: "opened", page: "/account" });
  const back = slotReducer(away, { type: "opened", page: "/profile" });

  expect(
    slotReducer(back, { type: "notified", notice: LATE, from: profile.visit }).kept,
  ).toBeNull();
});
