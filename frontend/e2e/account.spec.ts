import { expect, type Page, test } from "@playwright/test";
import {
  changesFrom,
  clickTwice,
  expectGoodPage,
  newEmail,
  signInAsNew,
  stayOnPage,
} from "./helpers";
import { answerAsPerson, HOSTED, letTimePass, newPerson, signIn } from "./sites";

const heading = (page: Page, name: string) => page.getByRole("heading", { name, exact: true });
const signInAgain = (page: Page) => page.getByRole("link", { name: "Sign in again to delete" });
const deleteButton = (page: Page) => page.getByRole("button", { name: "Delete my account" });
const signInLink = (page: Page) => page.getByRole("link", { name: "Sign in", exact: true });

/** What Chrome refuses under the site's content policy, forms and their redirects included. */
function refusedByPolicy(page: Page): string[] {
  const refused: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) refused.push(message.text());
  });
  return refused;
}

test.describe("on the hosted site", () => {
  test.use(HOSTED);

  test("someone signs in, sees their account and signs out, by keyboard", async ({ page }) => {
    const refused = refusedByPolicy(page);
    const person = newPerson();
    await page.goto("");
    await signInLink(page).focus();
    await page.keyboard.press("Enter");
    await answerAsPerson(page, person);

    await expect(page).toHaveURL(/\/profile$/);
    await page.getByRole("link", { name: "Your account: Ada Example" }).focus();
    await page.keyboard.press("Enter");
    await expect(heading(page, "Your account")).toBeVisible();
    await expect(page.getByText(person.email)).toBeVisible();
    await expect(heading(page, "AI allowance")).toBeVisible();
    await expect(page.getByText("0% used")).toHaveCount(2);
    await expect(page.getByText(/until the end of \w+ \d{4} \(UTC\)/)).toBeVisible();
    await expectGoodPage(page);

    await page.getByRole("button", { name: "Sign out", exact: true }).focus();
    await page.keyboard.press("Enter");
    await expect(signInLink(page)).toBeVisible();
    await expect(page).toHaveURL("/");
    expect(refused).toEqual([]);
  });

  test("signing out everywhere ends the other browser's session too", async ({ page, browser }) => {
    const refused = refusedByPolicy(page);
    const person = newPerson();
    const phone = await (await browser.newContext()).newPage();
    await signIn(phone, person);
    await expect(phone).toHaveURL(/\/profile$/);
    await signIn(page, person);
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();

    await page.getByRole("button", { name: "Sign out everywhere" }).click();

    await expect(signInLink(page)).toBeVisible();
    await expect(page).toHaveURL("/");
    await phone.goto("profile");
    await expect(signInLink(phone)).toBeVisible();
    expect(refused).toEqual([]);
    await phone.context().close();
  });

  for (const button of ["Sign out", "Sign out everywhere"]) {
    test(`"${button}" on a page older than the session says so and can be tried again`, async ({
      page,
      context,
    }) => {
      const person = newPerson();
      await signIn(page, person);
      await page.getByRole("link", { name: "Your account: Ada Example" }).click();
      await expect(heading(page, "Sign out everywhere")).toBeVisible();
      await page.route("**/api/v1/session", (route) => route.abort()); // it does not notice
      const other = await context.newPage();
      await other.goto("/auth/login");
      await answerAsPerson(other, person);
      await expect(other).toHaveURL(/\/profile$/);

      await page.getByRole("button", { name: button, exact: true }).click();
      await page.unroute("**/api/v1/session");
      await page.reload();

      await expect(heading(page, "You were not signed out")).toBeVisible();
      await expectGoodPage(page);
      const again = page.getByRole("main").getByRole("button", { name: button, exact: true });
      await again.focus();
      await page.keyboard.press("Enter");
      await expect(signInLink(page)).toBeVisible();
      await other.goto("profile");
      await expect(signInLink(other)).toBeVisible();
    });
  }

  for (const button of ["Sign out", "Sign out everywhere"]) {
    test(`two clicks at once on "${button}" sign out once`, async ({ page }) => {
      await signIn(page, newPerson());
      await page.getByRole("link", { name: "Your account: Ada Example" }).click();
      const sent: string[] = [];
      page.on("request", (request) => {
        if (request.method() === "POST") sent.push(new URL(request.url()).pathname);
      });

      await clickTwice(page.getByRole("button", { name: button, exact: true }));

      await expect(signInLink(page)).toBeVisible();
      await expect(page).toHaveURL("/");
      expect(sent).toHaveLength(1);
    });
  }

  test("signing out asks before typed text is lost, and can be done after staying", async ({
    page,
  }) => {
    await signIn(page, newPerson());
    const domains = page.getByRole("group").filter({ hasText: "Domain experience ·" });
    await domains.getByText("Domain experience ·").click();
    await domains.getByLabel("Domain", { exact: true }).fill("healthtech");
    const signOut = page.getByRole("button", { name: "Sign out", exact: true });
    const answers = ["dismiss", "accept"] as const;
    const asked: string[] = [];
    page.on("dialog", (dialog) => {
      const answer = answers[asked.length] ?? "accept";
      asked.push(dialog.type());
      return dialog[answer]();
    });

    await signOut.click();
    await expect.poll(() => asked).toEqual(["beforeunload"]);
    await expect(domains.getByLabel("Domain", { exact: true })).toHaveValue("healthtech");
    await signOut.click();

    await expect(signInLink(page)).toBeVisible();
    expect(asked).toHaveLength(2);
  });

  test("the download is a file with their data", async ({ page }) => {
    const person = newPerson();
    await signIn(page, person);
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();
    // Chrome now and then cancels a download that is asked for while the page still loads.
    await expect(page.getByText("No assistant is connected.")).toBeVisible();

    const [file] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("link", { name: "Download my data" }).click(),
    ]);

    expect(file.suggestedFilename()).toMatch(/^waystack-export-\d{4}-\d\d-\d\d\.json$/);
  });

  test("a deletion needs a new sign-in, then the typed words, and says it is done", async ({
    page,
  }) => {
    const refused = refusedByPolicy(page);
    const person = newPerson();
    await signIn(page, person);
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();
    await expect(page.getByText("You then have 10 minutes to delete it here.")).toBeVisible();
    await expect(deleteButton(page)).toBeHidden();
    for (const kept of [
      "at the AI providers, and search terms at Tavily",
      "up to ten weeks, backups included, also in a copy outside our server",
      "a coded fingerprint of each email address you used it with",
    ]) {
      await expect(page.getByText(kept)).toBeVisible();
    }
    await expect(page.getByText(/until the end of \w+ \d{4} \(UTC\); backups/)).toBeVisible();

    await signInAgain(page).click();
    await answerAsPerson(page, person);

    await expect(page).toHaveURL(/\/account#delete$/);
    await expect(heading(page, "Delete your account")).toBeInViewport();
    await page.getByLabel("to confirm").fill("yes");
    await deleteButton(page).click();
    await expect(page.getByRole("alert")).toHaveText(
      'To delete everything, type "delete everything" in the field.',
    );
    await expect(page.getByLabel("to confirm")).toHaveValue("yes");
    await expectGoodPage(page);
    await page.getByLabel("to confirm").fill("delete everything");
    await page.keyboard.press("Enter");

    await expect(heading(page, "Your data is deleted")).toBeVisible();
    await expect(page.getByText("and so is your account at the sign-in service.")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
    await expectGoodPage(page);
    await page.getByRole("link", { name: "To the start page" }).click();
    await expect(signInLink(page)).toBeVisible();
    expect(refused).toEqual([]);
  });

  test("ten minutes after the new sign-in, the deletion asks for another one", async ({ page }) => {
    const person = newPerson();
    await signIn(page, person);
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();
    await signInAgain(page).click();
    await answerAsPerson(page, person);
    await page.getByLabel("to confirm").fill("delete everything");
    await letTimePass(page, "11 minutes");

    await deleteButton(page).click();

    await expect(page.getByRole("alert")).toContainText("Sign in again first");
    await expect(signInAgain(page)).toBeVisible();
    await expect(deleteButton(page)).toBeHidden();
    await page.goto("profile");
    await expect(page.getByRole("link", { name: "Your account: Ada Example" })).toBeVisible();
  });

  test("a deletion that the sign-in service did not follow says so, and refuses a sign-in", async ({
    page,
  }) => {
    const person = newPerson("stuck");
    await signIn(page, person);
    await page.getByRole("link", { name: "Your account: Ada Example" }).click();
    await signInAgain(page).click();
    await answerAsPerson(page, person);
    await page.getByLabel("to confirm").fill("delete everything");
    await deleteButton(page).click();

    await expect(heading(page, "Your data is deleted")).toBeVisible();
    await expect(page.getByText("Your sign-in account is still being removed:")).toBeVisible();
    await expectGoodPage(page);

    await signIn(page, person);
    await expect(heading(page, "This account was deleted")).toBeVisible();
    await expectGoodPage(page);
  });

  for (const [email, reason] of [
    ["temporary", "Your sign-in now uses a temporary email address"],
    ["unverified", "Your sign-in has no verified email address any more"],
  ] as const) {
    test(`someone whose email is ${email} by now opens only their account page`, async ({
      page,
    }) => {
      const person = newPerson();
      const now =
        email === "temporary"
          ? { ...person, email: `${person.sub}@mailinator.com` }
          : { ...person, unverified: true };
      await signIn(page, person);
      await expect(page).toHaveURL(/\/profile$/);
      await page.getByRole("button", { name: "Sign out", exact: true }).click();

      await signIn(page, now);

      await expect(page).toHaveURL(/\/account$/);
      await expect(page.getByText(reason)).toBeVisible();
      await expect(page.getByText(person.email)).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
      await expect(page.getByRole("link", { name: "Download my data" })).toBeVisible();
      await expect(heading(page, "AI allowance")).toBeHidden();
      await expectGoodPage(page);
      for (const elsewhere of ["profile", "skill-map", "roadmaps/1", ""]) {
        await page.goto(elsewhere);
        await expect(page).toHaveURL(/\/account$/);
      }
      await signInAgain(page).click(); // they can still delete it
      await answerAsPerson(page, now);
      await expect(deleteButton(page)).toBeVisible();
      await page.getByRole("button", { name: "Sign out", exact: true }).click();
      await expect(signInLink(page)).toBeVisible();
    });
  }
});

test.describe("in local mode", () => {
  test("a profile is deleted after the typed words", async ({ page }) => {
    const { email } = await signInAsNew(page);
    await page.goto("account");
    await expect(page.getByText(email)).toBeVisible();
    await expect(heading(page, "Sign out everywhere")).toBeHidden();
    await expect(page.getByText("sign-in service")).toBeHidden();
    await expect(page.getByText("fingerprint")).toBeHidden();
    await expect(page.getByText("roadmaps, paths and evidence.")).toBeVisible();
    await expectGoodPage(page);

    await page.getByLabel("to confirm").fill("delete everything");
    await page.keyboard.press("Enter");

    await expect(page.getByText("are gone from this Waystack.")).toBeVisible();
    await page.getByRole("link", { name: "Choose another profile" }).click();
    await expect(heading(page, "Choose your profile")).toBeVisible();
    await expect(page.getByText(email)).toBeHidden();
  });

  test("the message shows although the page sees meanwhile that nobody is signed in", async ({
    page,
  }) => {
    await signInAsNew(page);
    await page.goto("account");
    // The data is gone, but the answer is not here yet: a sign-in service can take its time.
    let deleted = () => {};
    const isDeleted = new Promise<void>((resolve) => {
      deleted = resolve;
    });
    let answer = () => {};
    const mayAnswer = new Promise<void>((resolve) => {
      answer = resolve;
    });
    await page.route("**/api/v1/account/deletion", async (route) => {
      const response = await route.fetch();
      deleted();
      await mayAnswer;
      await route.fulfill({ response });
    });
    await page.getByLabel("to confirm").fill("delete everything");
    await page.keyboard.press("Enter");
    await isDeleted;
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange"))); // back to it
    await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();

    answer();

    await expect(heading(page, "Your data is deleted")).toBeVisible();
  });

  test("leaving with the words typed asks first; two clicks delete once and ask nothing", async ({
    page,
  }) => {
    await signInAsNew(page);
    await page.goto("account");
    const words = page.getByLabel("to confirm");
    await words.fill("delete everything");
    await page.getByRole("link", { name: "Skill profile" }).click();
    await expect(page.getByRole("dialog", { name: "Leave without saving?" })).toBeVisible();
    await stayOnPage(page);
    const asked: string[] = [];
    page.on("dialog", (dialog) => {
      asked.push(dialog.type());
      return dialog.accept();
    });
    const changes = changesFrom(page);

    await clickTwice(page.getByRole("button", { name: "Delete this profile" }));

    await expect(heading(page, "Your data is deleted")).toBeVisible();
    expect(changes).toEqual(["POST /account/deletion"]);
    expect(asked).toEqual([]);
  });

  test("the pages of a sign-in and of a deletion do not show to a developer", async ({ page }) => {
    await signInAsNew(page, `Maya ${newEmail().slice(0, 8)}`);

    await page.goto("sign-in-problem/expired");
    await expect(heading(page, "Page not found")).toBeVisible();
    await page.goto("account-deleted/none");
    await expect(heading(page, "Your account")).toBeVisible();
  });
});
