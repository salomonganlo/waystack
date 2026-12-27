import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, type Route } from "@playwright/test";

const API = "/api/v1";

/** Change something through the API as the developer of `page`, to prepare a test. */
export async function send<T>(page: Page, method: string, path: string, data?: object): Promise<T> {
  const session = await (await page.request.get(`${API}/session`)).json();
  const answer = await page.request.fetch(`${API}${path}`, {
    method,
    data,
    headers: { "X-CSRF-Token": session.csrf_token },
  });
  expect(answer.ok(), `${method} ${path}: ${await answer.text()}`).toBe(true);
  return answer.status() === 204 ? (undefined as T) : await answer.json();
}

export interface Developer {
  id: number;
  display_name: string;
  email: string;
}

/** A new developer, signed in. All tests share one database, so their email is always new and
 * nobody else's data may be counted. */
export function signInAsNew(page: Page, name = "Maya Example"): Promise<Developer> {
  return send(page, "POST", "/developers", { display_name: name, email: newEmail() });
}

export function newEmail(): string {
  return `${crypto.randomUUID()}@example.com`;
}

/** What every page must be: no accessibility mistake that axe can find, and nothing wider than
 * the screen. Call it in each state worth it: loaded, empty, refused. */
export async function expectGoodPage(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html)])).toEqual([]);
  const extra = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(extra, "pixels wider than the screen").toBe(0);
}

/** The page reads its data again, as when someone comes back to it; done when `address` has
 * answered and is drawn. */
export async function readAgain(page: Page, address: string): Promise<void> {
  const answered = page.waitForResponse(address);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await (await answered).finished();
  await expect(page.getByRole("status").filter({ hasText: "Loading…" })).toHaveCount(0);
}

/** Reading `address` fails from now on, until the function it gives is called. */
export async function refuseReads(page: Page, address: string): Promise<() => Promise<void>> {
  const refuse = (route: Route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 403, body: "" }) // not tried again, as a 500 would be
      : route.fallback();
  await page.route(address, refuse);
  return () => page.unroute(address, refuse);
}

/** Notes every other text that the element shows from now on, however short; `[]` when none. */
export async function recordText(page: Page, selector: string): Promise<() => Promise<string[]>> {
  const seen = await page.evaluateHandle((selector) => {
    const text = () => document.querySelector(selector)?.textContent ?? "";
    const seen = [text()];
    new MutationObserver(() => {
      if (seen.at(-1) !== text()) seen.push(text());
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
    return seen;
  }, selector);
  return () => seen.evaluate((texts) => texts.slice(1));
}

/** Two clicks with nothing between them, not even a render: `second` may be another button. */
export async function clickTwice(first: Locator, second = first): Promise<void> {
  const other = await second.elementHandle();
  await first.evaluate((button: HTMLElement, other) => {
    button.click();
    (other as HTMLElement).click();
  }, other);
}

/** The changes that the page asks the API for from now on, such as "POST /roadmaps", without those
 * that match `except`. */
export function changesFrom(page: Page, except?: RegExp): string[] {
  const changes: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "GET") return;
    const change = `${request.method()} ${request.url().split("/api/v1")[1]}`;
    if (!except?.test(change)) changes.push(change);
  });
  return changes;
}

/** A promise and the function that keeps it. */
export function signal(): { given: Promise<void>; give: () => void } {
  let give = () => {};
  const given = new Promise<void>((resolve) => {
    give = resolve;
  });
  return { given, give };
}

/** Until the page has drawn twice, so that what it does in its next frame is done. */
export const afterNextFrames = (page: Page) =>
  page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
  );

/** Stays when leaving asks. The page takes no key until the question is gone. */
export async function stayOnPage(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Stay on this page" }).click();
  await expect(page.getByRole("dialog", { name: "Leave without saving?" })).toBeHidden();
}
