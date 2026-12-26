import { expect, test } from "@playwright/test";
import { signInAsNew } from "./helpers";

// Playwright turns off the browser's back/forward cache, which people have on.
test.use({ launchOptions: { ignoreDefaultArgs: ["--disable-back-forward-cache"] } });

test("Back after switching shows the new developer's page, not the one left behind", async ({
  page,
}) => {
  await page.addInitScript(() => {
    window.addEventListener("pageshow", ({ persisted }) => {
      if (persisted) sessionStorage.setItem("restored", "yes");
    });
  });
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
  // Else this test shows nothing: the browser loaded the page anew by itself.
  expect(await page.evaluate(() => sessionStorage.getItem("restored"))).toBe("yes");
});
