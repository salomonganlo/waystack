import { expect, type Page, test } from "@playwright/test";
import {
  changesFrom,
  clickTwice,
  expectGoodPage,
  readAgain,
  recordText,
  refuseReads,
  send,
  signal,
  signInAsNew,
} from "./helpers";
import { assistantCalls, connectAssistant, HOSTED, newPerson, type Person, signIn } from "./sites";

const HELPER = "https://helper.example.com/oauth/client.json";
const OTHER = "https://other.example.org/client";
const LIST = "**/api/v1/account/assistants";

const card = (page: Page) => page.getByRole("region", { name: "Connected assistants" });
const row = (page: Page, name: string) =>
  card(page).getByRole("listitem").filter({ hasText: name });
const removeButton = (page: Page, name: string) =>
  card(page).getByRole("button", { name: `Remove access of ${name}`, exact: true });
const result = (page: Page) => card(page).getByRole("status");

async function openAccount(page: Page, person: Person): Promise<void> {
  await signIn(page, person);
  await expect(page).toHaveURL(/\/app\/profile$/);
  await page.getByRole("link", { name: "Your account: Ada Example" }).click();
}

/** Their account page, with these assistants connected. */
async function accountWith(page: Page, ...clients: string[]): Promise<Person> {
  const person = newPerson();
  await signIn(page, person); // the first sign-in makes the account
  await expect(page).toHaveURL(/\/app\/profile$/);
  for (const client of clients) await connectAssistant(page, person, client);
  await page.getByRole("link", { name: "Your account: Ada Example" }).click();
  await expect(card(page).getByRole("listitem")).toHaveCount(clients.length);
  return person;
}

test.describe("on the hosted site", () => {
  test.use(HOSTED);

  test("without an assistant, one sentence says what one is", async ({ page }) => {
    await openAccount(page, newPerson());

    await expect(
      card(page).getByText(/^No assistant is connected\. .*such as Claude/),
    ).toBeVisible();
    await expect(card(page).getByRole("button")).toHaveCount(0);
    await expect(card(page).getByText("Remove access")).toHaveCount(0);
    await expectGoodPage(page);
  });

  test("an assistant is removed by keyboard, and its next call is refused", async ({ page }) => {
    const person = await accountWith(page, OTHER, HELPER);
    const today = new Date().toLocaleDateString("en-GB", { timeZone: "UTC", year: "numeric" });
    await expect(card(page).getByRole("listitem")).toContainText([
      "helper.example.com",
      "other.example.org",
    ]);
    await expect(row(page, "helper.example.com")).toContainText(
      new RegExp(`First used \\d+ \\w+ ${today} · last used \\d+ \\w+ ${today}`),
    );
    await expect(card(page)).toContainText("refused from its next call on");
    await expect(card(page)).toContainText("connect it again");
    await expectGoodPage(page);

    await removeButton(page, "helper.example.com").focus();
    await page.keyboard.press("Enter");

    await expect(result(page)).toHaveText(
      "The access of helper.example.com was removed: it is refused from its next call on.",
    );
    await expect(row(page, "helper.example.com")).toHaveCount(0);
    await expect(card(page).getByRole("list").locator("..")).toBeFocused();
    await expectGoodPage(page);
    await page.keyboard.press("Tab"); // it goes on in the list, not at the top of the page
    await expect(removeButton(page, "other.example.org")).toBeFocused();
    expect(await assistantCalls(page, person, HELPER)).toBe("refused");
    expect(await assistantCalls(page, person, OTHER)).toBe("answered");

    await removeButton(page, "other.example.org").click();
    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();
    await expect(card(page).getByText("No assistant is connected.").locator("..")).toBeFocused();

    await connectAssistant(page, person, HELPER); // it can come back
    await page.reload();
    await expect(row(page, "helper.example.com")).toBeVisible();
  });

  test("the result is written into an empty live region that was there before", async ({
    page,
  }) => {
    await accountWith(page, HELPER);
    await expect(result(page)).toBeAttached();
    await expect(result(page)).toBeEmpty();
    const said = await recordText(page, "#assistants [role=status]");

    await removeButton(page, "helper.example.com").click();

    await expect(result(page)).toContainText("was removed");
    expect(await said()).toEqual([
      "Removing the access of helper.example.com…",
      "The access of helper.example.com was removed: it is refused from its next call on.",
    ]);
  });

  test("a full ID is only a detail, and its look-alike letters show", async ({ page }) => {
    const cyrillic = "https://helper.example.com/\u0441laude.ai"; // its "c" is a Cyrillic letter
    await accountWith(page, cyrillic);
    const helper = row(page, "helper.example.com");
    await expect(helper.getByText("laude.ai")).toBeHidden();
    await expect(removeButton(page, "helper.example.com")).toHaveAccessibleDescription(
      "https://helper.example.com/\\u{441}laude.ai",
    );

    await helper.locator("summary").focus();
    await page.keyboard.press("Enter");

    await expect(helper.getByText("https://helper.example.com/\\u{441}laude.ai")).toBeVisible();
    await expect(card(page)).not.toContainText("\u0441");
    await expectGoodPage(page);
  });

  test("a long name and a long ID wrap", async ({ page }) => {
    const long = `${"a".repeat(60)}.${"b".repeat(60)}.example.com`;
    await accountWith(page, `https://${long}/${"c".repeat(150)}`);
    await card(page).locator("summary").click();

    await expect(card(page).getByRole("listitem")).toContainText("b.example.com");
    await expect(card(page).getByRole("button")).toBeInViewport({ ratio: 1 });
    await expectGoodPage(page);
  });

  test("two clicks at once remove once, also on two assistants", async ({ page }) => {
    await accountWith(page, OTHER, HELPER);
    const changes = changesFrom(page);

    await clickTwice(
      removeButton(page, "helper.example.com"),
      removeButton(page, "other.example.org"),
    );
    await expect(row(page, "helper.example.com")).toHaveCount(0);
    expect(changes).toHaveLength(1);

    // The row goes at once; the other buttons wait until the list is read again.
    const other = removeButton(page, "other.example.org");
    await expect(other).not.toHaveAttribute("aria-disabled", "true");
    await clickTwice(other);
    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();
    expect(changes).toHaveLength(2);
  });

  test("one that was connected again meanwhile stays, and the page says so", async ({ page }) => {
    const person = await accountWith(page, HELPER);
    // As in another tab, which this page does not notice.
    const [{ id }] = await (
      await page.waitForFunction(async () => (await fetch("/api/v1/account/assistants")).json())
    ).jsonValue();
    await page.evaluate(async (id) => {
      const session = await (await fetch("/api/v1/session")).json();
      const headers = { "X-CSRF-Token": session.csrf_token };
      await fetch(`/api/v1/account/assistants/${id}`, { method: "DELETE", headers });
    }, id);
    await connectAssistant(page, person, HELPER);

    await removeButton(page, "helper.example.com").click();

    await expect(card(page).getByRole("alert")).toHaveText(
      "helper.example.com was connected again since this page was read, so it still has access. " +
        "To end that too, remove it again.",
    );
    await expect(card(page).getByRole("list").locator("..")).toBeFocused();
    await expectGoodPage(page);
    expect(await assistantCalls(page, person, HELPER)).toBe("answered");
    await removeButton(page, "helper.example.com").click(); // now the new one
    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();
    await expect(card(page).getByRole("alert")).toHaveCount(0);
    expect(await assistantCalls(page, person, HELPER)).toBe("refused");
  });

  test("a removal that fails says so, and the keyboard stays on its button", async ({ page }) => {
    const person = await accountWith(page, HELPER);
    const asked = signal();
    await page.route(`${LIST}/*`, async (route) => {
      await asked.given;
      await route.fulfill({ status: 500, body: "" });
    });
    await removeButton(page, "helper.example.com").focus();
    await page.keyboard.press("Enter");
    await expect(removeButton(page, "helper.example.com")).toHaveAttribute("aria-disabled", "true");
    await expect(result(page)).toHaveText("Removing the access of helper.example.com…");
    asked.give();

    await expect(card(page).getByRole("alert")).toContainText("Something went wrong in Waystack.");
    await expect(result(page)).toBeEmpty();
    await expect(removeButton(page, "helper.example.com")).toBeFocused();
    expect(await assistantCalls(page, person, HELPER)).toBe("answered");
  });

  test("a removal shows although the list can't be read again", async ({ page }) => {
    const person = await accountWith(page, OTHER, HELPER);
    const allowReads = await refuseReads(page, LIST);
    await removeButton(page, "helper.example.com").focus();
    await page.keyboard.press("Enter");

    await expect(result(page)).toContainText("The access of helper.example.com was removed");
    await expect(row(page, "helper.example.com")).toHaveCount(0);
    await expect(card(page).getByRole("alert")).toHaveCount(0);
    await expect(card(page).getByRole("list").locator("..")).toBeFocused();
    await removeButton(page, "other.example.org").click(); // and the one before stays away
    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();

    await allowReads();
    await connectAssistant(page, person, OTHER);
    await readAgain(page, LIST);
    await expect(row(page, "other.example.org")).toBeVisible();
    await expect(result(page)).toBeEmpty(); // it has access again
  });

  test("a removal whose answer is lost says so only while the row is there", async ({ page }) => {
    const person = await accountWith(page, HELPER);
    await page.evaluate(() => {
      const { fetch } = window;
      window.fetch = async (...asked) => {
        const answer = await fetch(...asked);
        if (asked[1]?.method === "DELETE") throw new TypeError("The answer is lost");
        return answer;
      };
    });
    await removeButton(page, "helper.example.com").focus();
    await page.keyboard.press("Enter");
    await expect(card(page).getByRole("alert")).toContainText("Waystack does not answer.");
    await expect(removeButton(page, "helper.example.com")).toBeFocused();

    await readAgain(page, LIST);

    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();
    await expect(card(page).getByRole("alert")).toHaveCount(0);
    await expect(card(page).locator(":focus")).toHaveCount(1);
    await connectAssistant(page, person, HELPER);
    await readAgain(page, LIST);
    await expect(removeButton(page, "helper.example.com")).toBeVisible();
    await expect(card(page).getByRole("alert")).toHaveCount(0); // it was about the one before
  });

  test("the download and the deletion name the assistants", async ({ page }) => {
    await openAccount(page, newPerson());

    const download = page.getByRole("region", { name: "Download your data" });
    await expect(download).toContainText("your connected assistants, and your AI use");
    const deletion = page.getByRole("region", { name: "Delete your account" });
    await expect(deletion).toContainText("evidence, the list of your connected assistants, and");
  });

  test("someone whose email is refused by now can still remove one", async ({ page }) => {
    const person = await accountWith(page, HELPER);
    await page.getByRole("button", { name: "Sign out", exact: true }).click();
    await signIn(page, { ...person, unverified: true });
    await expect(page).toHaveURL(/\/app\/account$/);

    await removeButton(page, "helper.example.com").click();

    await expect(card(page).getByText("No assistant is connected.")).toBeVisible();
    await expectGoodPage(page);
    expect(await assistantCalls(page, person, HELPER)).toBe("refused");
  });
});

test("local mode has no list of assistants, and does not ask for one", async ({ page }) => {
  await signInAsNew(page);
  const asked: string[] = [];
  page.on("request", (request) => asked.push(new URL(request.url()).pathname));
  await page.goto("account");
  await expect(page.getByRole("heading", { name: "Download your data" })).toBeVisible();

  await expect(card(page)).toHaveCount(0);
  await expect(page.getByRole("main")).not.toContainText("assistant");
  expect(asked).not.toContain("/api/v1/account/assistants");
  expect(await send(page, "GET", "/account/assistants")).toEqual([]);
});
