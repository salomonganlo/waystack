import { expect, type Page, test } from "@playwright/test";
import { expectGoodPage, readAgain, recordText, send, signInAsNew } from "./helpers";
import { HOSTED, letTimePass, newPerson, signIn, WITH_MARKET } from "./sites";

// Until the profile page shows the settings: a page of the tests' own (`parts/main.tsx`).
const SETTINGS = "parts/settings";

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
