import { expect, type Page, test } from "@playwright/test";
import { signInAsNew } from "./helpers";

// Playwright turns off the browser's back/forward cache, which people have on.
test.use({ launchOptions: { ignoreDefaultArgs: ["--disable-back-forward-cache"] } });

/** Keeps what a page shows at the moment the browser brings it back, before it is loaded again. */
async function watchRestoredPages(page: Page): Promise<void> {
  await page.addInitScript(() => {
    window.addEventListener("pageshow", ({ persisted }) => {
      const shown = document.getElementById("root")?.textContent;
      if (persisted) sessionStorage.setItem("restored", `shown: ${shown}`);
    });
  });
}

/** Null when no page was restored: the browser loaded it anew by itself, and the test proves
 * nothing. */
const shownWhenRestored = (page: Page) =>
  page.evaluate(() => sessionStorage.getItem("restored")?.trim() ?? null);

test("Back after switching shows the new developer's page, not the one left behind", async ({
  page,
}) => {
  await watchRestoredPages(page);
  await signInAsNew(page, "Maya Example");
  await page.goto("profile");
  await page.getByRole("link", { name: "Your account" }).click();
  await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
  await page.getByRole("button", { name: "Switch developer" }).click();
  await page.getByLabel("Display name").fill("Leo Example");
  await page.getByLabel("Email").fill(`${crypto.randomUUID()}@example.com`);
  await page.getByRole("button", { name: "Create profile" }).click();
  await expect(page.getByRole("link", { name: "Your account: Leo Example" })).toBeVisible();

  // To the page that Maya left: the picker keeps no place of its own in the history.
  await page.evaluate(() => history.back());

  await expect(page).toHaveURL(/\/app\/account$/);
  await expect(page.getByRole("link", { name: "Your account: Leo Example" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
  await expect(page.getByText("Maya Example")).toBeHidden();
  expect(await shownWhenRestored(page)).toBe("shown:");
});

test("Back never shows the former developer, not even until the page is loaded again", async ({
  page,
}) => {
  await watchRestoredPages(page);
  await signInAsNew(page, "Maya Example");
  await page.goto("profile");
  await page.getByRole("link", { name: "Open it in the current pages" }).click();
  await expect(page.locator("[data-developer-name]")).toHaveText("Maya Example");
  await signInAsNew(page, "Leo Example"); // the switch, without a page of its own

  await page.evaluate(() => history.back());

  await expect(page.getByRole("link", { name: "Your account: Leo Example" })).toBeVisible();
  expect(await shownWhenRestored(page)).toBe("shown:");
});
