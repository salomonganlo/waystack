import { expect, type Page, test } from "@playwright/test";
import { expectGoodPage } from "./helpers";
import { answerAsPerson, HOSTED, HOSTED_WITHOUT_SERVICE, newPerson, signIn } from "./sites";

/** The page that says why, with one way on; that way works. */
async function expectProblem(page: Page, title: string, action: string): Promise<void> {
  await expect(page.getByRole("heading", { name: title })).toBeVisible();
  await expect(page).toHaveTitle(`${title} · Waystack`);
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to the start page" })).toBeVisible();
  await expectGoodPage(page);
  const wayOn = page
    .getByRole("main")
    .getByRole("link", { name: action })
    .or(page.getByRole("button", { name: action }));
  await wayOn.focus();
  await page.keyboard.press("Enter");
}

const atTheService = (page: Page) =>
  expect(page.getByRole("heading", { name: "Sign-in service" })).toBeVisible();
const atTheStart = (page: Page) =>
  expect(page.getByRole("link", { name: "Sign in", exact: true })).toBeVisible();

const OTHER_ACCOUNT = "Sign out and use another account";

test.describe("with a sign-in service", () => {
  test.use(HOSTED);

  test("a cancelled sign-in", async ({ page }) => {
    await page.goto("");
    await page.getByRole("link", { name: "Sign in" }).click();
    await page.getByRole("button", { name: "Cancel" }).click();

    await expectProblem(page, "You are not signed in", "Sign in again");
    await atTheService(page);
  });

  test("a sign-in that is used twice", async ({ page }) => {
    await page.goto("");
    await page.getByRole("link", { name: "Sign in" }).click();
    const callback = page.waitForRequest("**/auth/callback?*");
    const person = newPerson();
    await answerAsPerson(page, { ...person, unverified: true });
    const used = (await callback).url();
    await expect(page.getByRole("alert")).toBeVisible();

    await page.goto(used);

    await expectProblem(page, "This sign-in is no longer valid", "Sign in again");
    await atTheService(page);
  });

  test("a sign-in service that fails in the middle", async ({ page }) => {
    await signIn(page, newPerson("broken"));

    await expectProblem(page, "Signing in does not work right now", "Try again");
    await atTheService(page);
  });

  test("an email that is not verified", async ({ page }) => {
    await signIn(page, { ...newPerson(), unverified: true });

    await expectProblem(page, "Waystack needs a verified email", OTHER_ACCOUNT);
    await atTheStart(page);
  });

  test("a temporary email", async ({ page }) => {
    const person = newPerson();
    await signIn(page, { ...person, email: `${person.sub}@mailinator.com` });

    await expectProblem(page, "Waystack does not accept temporary email addresses", OTHER_ACCOUNT);
    await atTheStart(page);
  });

  test("a name that is none of them", async ({ page }) => {
    await page.goto("sign-in-problem/constructor");

    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  });
});

test.describe("while the sign-in service is down", () => {
  test.use(HOSTED_WITHOUT_SERVICE);

  test("signing in says so, and can be tried again", async ({ page }) => {
    await page.goto("");
    await page.getByRole("link", { name: "Sign in" }).click();

    await expectProblem(page, "Signing in does not work right now", "Try again");
    await expect(page.getByRole("heading", { name: "Signing in does not work" })).toBeVisible();
  });

  test("signing out says that the service may still know the person", async ({ page }) => {
    await page.goto("sign-in-problem/temporary-email");
    await page.getByRole("button", { name: OTHER_ACCOUNT }).click();

    await expectProblem(page, "You are signed out of Waystack", OTHER_ACCOUNT);
    await expect(page.getByRole("heading", { name: "You are signed out" })).toBeVisible();
  });
});
