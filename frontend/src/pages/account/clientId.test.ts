import { expect, test } from "vitest";
import { plainId } from "./clientId";

test("an ID of plain characters stays as it is", () => {
  const id = "https://helper.example.com/oauth/client.json?a=1#b";
  expect(plainId(id)).toBe(id);
});

test("every other character shows as its code, so that none passes for a plain one", () => {
  expect(plainId("https://\u0441laude.ai/")).toBe("https://\\u{441}laude.ai/");
  expect(plainId("a b\u202e\u{1f600}\ud800")).toBe("a\\u{20}b\\u{202e}\\u{1f600}\\u{d800}");
});
