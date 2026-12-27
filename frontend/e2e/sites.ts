import { expect, type Page } from "@playwright/test";

// The sites of `tests/website_sites.py`, one server on this machine. Give one to `test.use()`.
// `playwright.config.ts` leads the names to it.

export const HOSTED = { baseURL: "https://waystack.example.com/app/", ignoreHTTPSErrors: true };
/** Its sign-in service does not answer. */
export const HOSTED_WITHOUT_SERVICE = {
  baseURL: "https://down.example.com/app/",
  ignoreHTTPSErrors: true,
};
/** Local mode with an invented job market and AI. */
export const WITH_MARKET = { baseURL: "https://127.0.0.1:8012/app/", ignoreHTTPSErrors: true };
/** Local mode without a search key, with the AI switched off. */
export const WITHOUT_KEYS = { baseURL: "https://localhost:8012/app/", ignoreHTTPSErrors: true };

export interface Person {
  /** Who it is at the sign-in service: "broken-…" gets an error there, "stuck-…" can't be deleted. */
  sub: string;
  email: string;
  unverified?: boolean;
}

export function newPerson(kind = "person"): Person {
  const id = crypto.randomUUID();
  return { sub: `${kind}-${id}`, email: `${id}@example.com` };
}

/** On the sign-in service's page: say who it is, by keyboard, and go back. */
export async function answerAsPerson(page: Page, person: Person): Promise<void> {
  await expect(page.getByRole("heading", { name: "Sign-in service" })).toBeVisible();
  await page.getByLabel("Person").fill(person.sub);
  await page.getByLabel("Email").fill(person.email);
  await page.getByLabel("Not verified").setChecked(person.unverified ?? false);
  await page.getByLabel("Email").press("Enter");
}

export async function signIn(page: Page, person: Person): Promise<void> {
  await page.goto("");
  await page.getByRole("link", { name: "Sign in" }).click();
  await answerAsPerson(page, person);
}

/** Every request from now on is made at a later time: "11 minutes", "40 days". */
export async function letTimePass(page: Page, time: string): Promise<void> {
  await page.context().setExtraHTTPHeaders({ "X-Test-Later": time });
}
