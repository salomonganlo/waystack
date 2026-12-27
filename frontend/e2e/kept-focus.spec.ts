import { expect, type Locator, type Page, test } from "@playwright/test";
import { readAgain, refuseReads, send, signInAsNew } from "./helpers";
import { letTimePass, WITHOUT_SEARCH } from "./sites";

// A button that disappears with what it acts on: `useKeptFocus` (`src/focus.ts`). Reading the page
// again fails here at first, so the change is answered while the button is still drawn.

test.use(WITHOUT_SEARCH);

interface Disappearing {
  button: Locator;
  /** The card that the keyboard stays in. */
  card: Locator;
  /** What the page reads to know that the button must go. */
  address: string;
}

const settings = (page: Page, title: string) =>
  page.getByRole("group").filter({ has: page.getByText(`${title} ·`) });

async function domain(page: Page): Promise<Disappearing> {
  await send(page, "POST", "/profile/domains", { domain: "healthtech", years: 1 });
  await page.goto("profile?open=domains");
  const card = settings(page, "Domain experience");
  const button = card.getByRole("button", { name: "Remove healthtech" });
  return { button, card, address: "**/api/v1/profile/domains" };
}

async function runway(page: Page): Promise<Disappearing> {
  await send(page, "PUT", "/profile/runway", { duration: "10 weeks" });
  await page.goto("profile?open=runway");
  const card = settings(page, "Runway");
  const button = card.getByRole("button", { name: "Clear runway" });
  return { button, card, address: "**/api/v1/profile/runway" };
}

async function oldRunway(page: Page): Promise<Disappearing> {
  await send(page, "PUT", "/profile/runway", { duration: "10 weeks" });
  await letTimePass(page, "40 days");
  await page.goto("profile"); // the card is open by itself: it asks something
  const card = settings(page, "Runway");
  const button = card.getByRole("button", { name: "Yes, 10 weeks from today" });
  return { button, card, address: "**/api/v1/profile/runway" };
}

async function company(page: Page): Promise<Disappearing> {
  const { id } = await send<{ id: number }>(page, "POST", "/roadmaps", {
    template_id: "python-backend",
  });
  await send(page, "POST", `/roadmaps/${id}/target-companies`, { name: "CareLink" });
  await page.goto(`roadmaps/${id}`);
  const card = page.getByRole("region", { name: "Market demand" });
  const button = card.getByRole("button", { name: "Remove CareLink" });
  return { button, card, address: `**/api/v1/roadmaps/${id}/market` };
}

/** The button's change is made, and the button is still there; what makes it go. */
async function pressed(page: Page, { button, address }: Disappearing) {
  await expect(button).toBeVisible();
  const allowReads = await refuseReads(page, address);
  await button.focus();
  const changed = page.waitForResponse((answer) => answer.request().method() !== "GET");
  await page.keyboard.press("Enter");
  expect((await changed).ok()).toBe(true);
  await expect(button).not.toHaveAttribute("aria-disabled", "true"); // all is answered
  return async () => {
    await expect(button).toBeVisible();
    await allowReads();
    await readAgain(page, address);
    await expect(button).toHaveCount(0);
  };
}

for (const [name, prepare] of [
  ["a removed domain", domain],
  ["a cleared runway", runway],
  ["a confirmed runway", oldRunway],
  ["a removed company", company],
] as const) {
  test(`the keyboard stays in the card of ${name}, however late the button goes`, async ({
    page,
  }) => {
    await signInAsNew(page);
    const change = await prepare(page);
    const letItGo = await pressed(page, change);
    await expect(change.button).toBeFocused();

    await letItGo();

    await expect(change.card.locator(":focus")).toHaveCount(1);
  });
}

test("focus that the person moved meanwhile stays where it is", async ({ page }) => {
  await signInAsNew(page);
  const letItGo = await pressed(page, await domain(page));
  const elsewhere = page.getByRole("link", { name: "Your account" });
  await elsewhere.focus();

  await letItGo();

  await expect(elsewhere).toBeFocused();
});

test("someone who clicked where nothing takes the keyboard is not taken back", async ({ page }) => {
  await signInAsNew(page);
  const letItGo = await pressed(page, await domain(page));
  await page.getByRole("banner").click({ position: { x: 2, y: 2 } });
  await expect(page.locator(":focus")).toHaveCount(0);

  await letItGo();

  await expect(page.locator(":focus")).toHaveCount(0);
});
