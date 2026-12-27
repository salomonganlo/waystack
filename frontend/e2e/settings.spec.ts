import { expect, type Page, test } from "@playwright/test";
import {
  changesFrom,
  clickTwice,
  expectGoodPage,
  readAgain,
  recordText,
  send,
  signal,
  signInAsNew,
  stayOnPage,
} from "./helpers";
import { HOSTED, letTimePass, newPerson, signIn, WITH_MARKET } from "./sites";

const SETTINGS = "profile";

/** A card by its title; it is folded until its first line is clicked. */
const card = (page: Page, title: string) =>
  page.getByRole("group").filter({ has: page.getByText(`${title} ·`) });
const firstLine = (page: Page, title: string) => card(page, title).getByText(`${title} ·`);

test.use(WITH_MARKET);

test("domains are added, changed and removed, by keyboard", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  const domains = card(page, "Domain experience");
  await expect(firstLine(page, "Domain experience")).toHaveText("Domain experience · none yet");
  await firstLine(page, "Domain experience").focus();
  await page.keyboard.press("Enter");
  await expect(domains.getByText("No domain experience yet.")).toBeVisible();
  await expect(domains.locator('option[value="fintech"]')).toBeAttached();

  await domains.getByLabel("Domain", { exact: true }).fill("healthtech");
  await page.keyboard.press("Tab");
  await page.keyboard.type("3");
  await page.keyboard.press("Enter");
  await expect(firstLine(page, "Domain experience")).toHaveText(
    "Domain experience · healthtech (3 years)",
  );
  await expect(domains.getByLabel("Domain", { exact: true })).toHaveValue("");
  await expectGoodPage(page);

  const years = domains.getByLabel("Years in healthtech");
  await years.fill("1");
  await domains.getByRole("button", { name: "Save healthtech" }).focus();
  await page.keyboard.press("Enter");
  await expect(firstLine(page, "Domain experience")).toContainText("healthtech (1 year)");
  await expect(domains.getByRole("button", { name: "Save healthtech" })).toBeFocused();

  // The same domain again, in another spelling: its years change, in its row too.
  await domains.getByLabel("Domain", { exact: true }).fill("HEALTHTECH");
  await domains.getByLabel("Years", { exact: true }).fill("5");
  await domains.getByRole("button", { name: "Add domain" }).click();
  await expect(firstLine(page, "Domain experience")).toHaveText(
    "Domain experience · healthtech (5 years)",
  );
  await expect(years).toHaveValue("5");

  await domains.getByRole("button", { name: "Remove healthtech" }).focus();
  await page.keyboard.press("Enter");
  await expect(firstLine(page, "Domain experience")).toHaveText("Domain experience · none yet");
  await expect(page.locator("body")).not.toBeFocused(); // the keyboard stays in the card
});

test("typed settings are asked about until they are saved", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  const question = page.getByRole("dialog", { name: "Leave without saving?" });
  const leave = () => page.getByRole("link", { name: "Your account: Maya Example" }).click();
  for (const [title, label, text] of [
    ["Domain experience", "Domain", "healthtech"],
    ["Runway", "(a duration from today)", "10 weeks"],
  ] as const) {
    await firstLine(page, title).click();
    const field = card(page, title).getByLabel(label, { exact: label === "Domain" });
    await field.fill(text);
    await leave();
    await expect(question).toBeVisible();
    await stayOnPage(page);
    await field.press("Enter");
    await expect(field).toHaveValue("");
  }

  await leave();
  await expect(page).toHaveURL(/\/account$/);
});

test("typed settings are let go as soon as they are saved, while the page is read again", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  const domains = card(page, "Domain experience");
  const domain = domains.getByLabel("Domain", { exact: true });
  await firstLine(page, "Domain experience").click();
  await domain.fill("healthtech");
  await domain.press("Enter");
  const years = domains.getByLabel("Years in healthtech");
  await expect(years).toHaveValue("1");
  // From here on, reading the page again takes long.
  const [reading, late] = [signal(), signal()];
  await page.route("**/profile/runway", async (route) => {
    reading.give();
    await late.given;
    await route.fallback().catch(() => {}); // the page may not wait any more
  });

  await domain.fill("fintech");
  await domain.press("Enter");
  await reading.given;
  await expect(domain).toHaveValue("");
  await years.fill("7");
  await years.press("Enter");
  await expect(firstLine(page, "Domain experience")).toContainText("healthtech (7 years)");
  await expect(years).toHaveValue("7");

  await page.getByRole("link", { name: "Your account: Maya Example" }).click();
  await expect(page).toHaveURL(/\/account$/);
  late.give();
});

test("two clicks at once change a setting once", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  await firstLine(page, "Domain experience").click();
  await firstLine(page, "Runway").click();
  const changes = changesFrom(page);
  const button = (name: string) => page.getByRole("button", { name, exact: true });

  await card(page, "Domain experience").getByLabel("Domain", { exact: true }).fill("healthtech");
  await clickTwice(button("Add domain"));
  await expect(button("Remove healthtech")).toBeVisible();
  await clickTwice(button("Save healthtech"), button("Remove healthtech"));
  await expect(button("Save healthtech")).toBeEnabled();
  await clickTwice(button("Remove healthtech"));
  await expect(button("Remove healthtech")).toBeHidden();
  await card(page, "Runway").getByRole("textbox").fill("10 weeks");
  await clickTwice(button("Save runway"));
  await expect(button("Clear runway")).toBeVisible();
  await clickTwice(button("Clear runway"));
  await expect(button("Clear runway")).toBeHidden();

  expect(changes.map((change) => change.replace(/\d+$/, "N"))).toEqual([
    "POST /profile/domains",
    "PUT /profile/domains/N",
    "DELETE /profile/domains/N",
    "PUT /profile/runway",
    "DELETE /profile/runway",
  ]);
});

test("a refused runway says why and keeps what was typed; a set one reaches the header", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  await expect(firstLine(page, "Runway")).toHaveText("Runway · not set");
  await firstLine(page, "Runway").click();
  const runway = card(page, "Runway");
  const duration = runway.getByRole("textbox");

  await duration.fill("soon");
  await page.keyboard.press("Enter");
  await expect(runway.getByRole("alert")).toHaveText(
    "Enter a duration such as 6 months or 10 weeks.",
  );
  await expect(duration).toHaveValue("soon");
  await expect(duration).toHaveAttribute("aria-invalid", "true");
  await expectGoodPage(page);

  await duration.fill("10 weeks");
  await page.keyboard.press("Enter");
  await expect(firstLine(page, "Runway")).toHaveText(/^Runway · ends \d+ \w{3} \d{4}$/);
  await expect(runway.getByText(/^Your runway ends on .* \(set on .*\)\.$/)).toBeVisible();
  await expect(page.getByRole("link", { name: /^Runway ends .* · 10 weeks left$/ })).toBeVisible();

  await runway.getByRole("button", { name: "Clear runway" }).click();
  await expect(runway.getByText("No runway set.")).toBeVisible();
  await expect(page.getByRole("link", { name: /^Runway ends/ })).toBeHidden();
});

test("an old runway asks whether it still holds, and starts again from today", async ({ page }) => {
  await signInAsNew(page);
  await send(page, "PUT", "/profile/runway", { duration: "10 weeks" });
  await letTimePass(page, "40 days");
  await page.goto(SETTINGS);

  const runway = card(page, "Runway");
  await expect(runway.getByText("Is your runway still 10 weeks?")).toBeVisible(); // it is unfolded
  await expectGoodPage(page);
  await runway.getByRole("button", { name: "Yes, 10 weeks from today" }).click();

  await expect(runway.getByText("Is your runway still 10 weeks?")).toBeHidden();
  await expect(page.getByRole("link", { name: /^Runway ends .* · 10 weeks left$/ })).toBeVisible();
  await expect(runway.getByText("Your runway ends on")).toBeVisible(); // and it stays open
});

test("a runway that has ended says so", async ({ page }) => {
  await signInAsNew(page);
  await send(page, "PUT", "/profile/runway", { duration: "10 weeks" });
  await letTimePass(page, "100 days");
  await page.goto(SETTINGS);

  const runway = card(page, "Runway");
  await expect(runway.getByText(/^Your runway ended on .*, so every step now falls/)).toBeVisible();
  await expect(runway.getByRole("button", { name: "Yes, 10 weeks from today" })).toBeVisible();
  await expectGoodPage(page);
});

test("the preferred model is chosen and kept", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  await expect(firstLine(page, "Preferred model")).toHaveText("Preferred model · Default order");
  await firstLine(page, "Preferred model").click();
  const model = page.getByRole("combobox", { name: "Model" });

  await model.selectOption({ label: "OpenAI · gpt-y" });

  await expect(firstLine(page, "Preferred model")).toHaveText("Preferred model · OpenAI · gpt-y");
  await expectGoodPage(page);
  await page.reload();
  await expect(firstLine(page, "Preferred model")).toHaveText("Preferred model · OpenAI · gpt-y");
  await expect(model).toBeHidden(); // folded again
});

for (const [title, address, content] of [
  ["Runway", "?open=runway#runway", "Save runway"],
  ["Preferred model", "?open=model#model-picker", "Save model"],
] as const) {
  test(`an address unfolds the card it names and scrolls to it: ${title}`, async ({ page }) => {
    await signInAsNew(page);
    await page.goto(SETTINGS);
    await expect(firstLine(page, title)).not.toBeInViewport(); // far down the page

    await page.goto(`${SETTINGS}${address}`);

    await expect(firstLine(page, title)).toBeInViewport({ ratio: 1 });
    await expect(page.getByRole("button", { name: content })).toBeInViewport({ ratio: 1 });
  });
}

test("no runway stays quiet while it is read again", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);
  await firstLine(page, "Runway").click();
  await expect(card(page, "Runway").getByText("No runway set.")).toBeVisible();
  const changes = await recordText(page, "#runway");

  await readAgain(page, "**/api/v1/profile/runway");

  expect(await changes()).toEqual([]);
});

test("without an allowance there is no card for it", async ({ page }) => {
  await signInAsNew(page);
  await page.goto(SETTINGS);

  await expect(firstLine(page, "Preferred model")).toHaveText("Preferred model · Default order");
  await expect(page.getByText("AI allowance")).toBeHidden();
});

test("the allowance says how much is used and when it starts again", async ({ page }) => {
  await signInAsNew(page);
  await page.route("**/api/v1/profile/ai-allowance", (route) =>
    route.fulfill({
      json: {
        periods: [
          { period: "month", percent_used: 40, resets_on: "2027-01-01" },
          { period: "day", percent_used: 75, resets_on: "2026-12-28" },
        ],
      },
    }),
  );
  await page.goto(SETTINGS);
  await expect(firstLine(page, "AI allowance")).toHaveText("AI allowance · 75% used today");

  await firstLine(page, "AI allowance").click();

  await expect(page.getByText("Starts again on 1 January (UTC)")).toBeVisible();
  await expect(page.getByText("Starts again on 28 December (UTC)")).toBeVisible();
  await expect(page.getByText("It belongs to your email address")).toBeHidden();
  await expectGoodPage(page);
});

test.describe("on the hosted site", () => {
  test.use(HOSTED);

  test("the account page shows the real allowance of the account", async ({ page }) => {
    await signIn(page, newPerson());
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();

    await expect(page.getByText("It belongs to your email address")).toBeVisible();
    await expect(page.getByText(/^Starts again on \d+ \w+ \(UTC\)$/)).toHaveCount(2);
  });
});
