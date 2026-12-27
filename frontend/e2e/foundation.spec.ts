import { expect, type Page, test } from "@playwright/test";
import { expectGoodPage, newEmail, send, signInAsNew } from "./helpers";

const signedInAs = (page: Page, name: string) =>
  expect(page.getByRole("link", { name: `Your account: ${name}` })).toBeVisible();
const switchDeveloper = (page: Page) => page.getByRole("button", { name: "Switch developer" });
const picker = (page: Page) => page.getByRole("heading", { name: "Choose your profile" });

test("a developer creates a profile, switches and picks one, by keyboard alone", async ({
  page,
}) => {
  const [first, second] = [newEmail(), newEmail()];
  await page.goto("");
  await expect(picker(page)).toBeVisible();
  await expectGoodPage(page);

  await page.getByLabel("Display name").focus();
  await page.keyboard.type("Maya Example");
  await page.keyboard.press("Tab");
  await page.keyboard.type(first);
  await page.keyboard.press("Enter");
  await signedInAs(page, "Maya Example");
  await expect(page).toHaveURL(/\/profile$/);
  await expectGoodPage(page);

  await switchDeveloper(page).focus();
  await page.keyboard.press("Enter");
  await expect(picker(page)).toBeVisible();
  await expect(page).toHaveURL("/");

  await page.getByLabel("Display name").fill("Leo Example");
  await page.getByLabel("Email").fill(second);
  await page.getByRole("button", { name: "Create profile" }).click();
  await signedInAs(page, "Leo Example");

  await switchDeveloper(page).click();
  await page.getByRole("listitem").filter({ hasText: first }).getByRole("button").focus();
  await page.keyboard.press("Enter");
  await signedInAs(page, "Maya Example");
});

test("a refused new profile says why, marks the field and keeps what was typed", async ({
  page,
}) => {
  const { email } = await signInAsNew(page);
  await send(page, "DELETE", "/session/developer");
  await page.goto("");

  await page.getByLabel("Display name").fill("Leo Example");
  await page.getByLabel("Email").fill(email);
  await page.getByRole("button", { name: "Create profile" }).click();

  await expect(page.getByRole("alert")).toContainText("already exists: pick it from the list.");
  await expect(page.getByLabel("Email")).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("Display name")).toHaveValue("Leo Example");
  await expect(page.getByLabel("Display name")).not.toHaveAttribute("aria-invalid");
  await expectGoodPage(page);
});

test("the longest name fits on the screen", async ({ page }) => {
  const name = "M".repeat(80);
  await signInAsNew(page, name);
  await page.goto("profile");
  await signedInAs(page, name);
  await expectGoodPage(page);

  await switchDeveloper(page).click();
  await expect(page.getByRole("button", { name })).not.toHaveCount(0);
  await expectGoodPage(page);
});

test("a usual name stays whole beside a long email", async ({ page }) => {
  const email = newEmail().slice(-44);
  await send(page, "POST", "/developers", { display_name: "Maya Example", email });
  await send(page, "DELETE", "/session/developer");
  await page.goto("");

  const row = page.getByRole("listitem").filter({ hasText: email });
  const button = await row.getByRole("button", { name: "Maya Example" }).boundingBox();

  expect(button?.height, "one line of text").toBeLessThan(40);
  await expectGoodPage(page);
});

test("another roadmap is another page: nothing on screen is kept from the one before", async ({
  page,
}) => {
  await signInAsNew(page);
  const open = (template_id: string) =>
    send<{ id: number }>(page, "POST", "/roadmaps", { template_id });
  const first = await open("python-backend");
  const second = await open("data-engineer");
  await page.goto(`roadmaps/${first.id}`);
  await page.getByLabel("Add a skill to the gap").fill("Typed for the first");

  await page.evaluate((id) => {
    history.pushState(null, "", `/roadmaps/${id}`);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, second.id);

  await expect(page.getByRole("heading", { name: "Data engineer", exact: true })).toBeVisible();
  await expect(page.getByLabel("Add a skill to the gap")).toHaveValue("");
});

test("nothing of one developer shows after switching to another (#207)", async ({ page }) => {
  await signInAsNew(page, "Maya Example");
  await page.goto("");
  await signedInAs(page, "Maya Example");
  await expect(page).toHaveURL(/\/profile$/); // the start page leads there, and drops its notices
  // Empty, but there: a screen reader only says what appears in a region that it knows.
  await expect(page.locator("main > div[role=status]")).toHaveText("");
  // A notice for Maya, and an answer for them that comes only once Leo is there.
  await page.route("**/api/v1/session/developer", (route) => route.fulfill({ status: 500 }), {
    times: 1,
  });
  await switchDeveloper(page).click();
  const notice = page.getByText("Something went wrong in Waystack.");
  await expect(notice).toBeVisible();
  let answerLate = () => {};
  const leoIsThere = new Promise<void>((resolve) => {
    answerLate = resolve;
  });
  await page.route(
    "**/api/v1/header",
    async (route) => {
      const answer = await route.fetch();
      await leoIsThere;
      await route.fulfill({ response: answer }).catch(() => {}); // the page that asked is gone
    },
    { times: 1 },
  );

  await switchDeveloper(page).click();
  await expect(picker(page)).toBeVisible();
  await expect(notice).toBeHidden();
  await page.getByLabel("Display name").fill("Leo Example");
  await page.getByLabel("Email").fill(newEmail());
  await page.getByRole("button", { name: "Create profile" }).click();
  await signedInAs(page, "Leo Example");
  answerLate();

  await expect(page.getByRole("button", { name: "Switch developer" })).toBeEnabled();
  await signedInAs(page, "Leo Example");
  await expect(notice).toBeHidden();
  await expect(page.getByText("Maya Example")).toBeHidden();
});

test("a switch in another tab opens this one again for the new developer", async ({
  page,
  context,
}) => {
  await signInAsNew(page, "Maya Example");
  await page.goto("skill-map");
  await signedInAs(page, "Maya Example");

  await signInAsNew(await context.newPage(), "Leo Example");
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange"))); // back to it

  await signedInAs(page, "Leo Example");
  await expect(page).toHaveURL(/\/profile$/);
});

test("an old CSRF token is refused, and trying again works", async ({ page }) => {
  await page.goto("");
  await expect(picker(page)).toBeVisible();
  await page.context().clearCookies(); // the app restarted: this session is unknown

  await page.getByLabel("Display name").fill("Maya Example");
  await page.getByLabel("Email").fill(newEmail());
  const newToken = page.waitForResponse("**/api/v1/session");
  await page.getByRole("button", { name: "Create profile" }).click();
  await expect(page.getByRole("alert")).toHaveText("This page was out of date. Please try again.");
  await (await newToken).finished();

  await page.getByRole("button", { name: "Create profile" }).click();
  await signedInAs(page, "Maya Example");
});

test("the header shows the active roadmap, the deadline and the skill map", async ({ page }) => {
  await signInAsNew(page);
  await send(page, "PUT", "/profile/runway", { duration: "6 months" });
  await page.goto("");
  await expect(
    page.getByRole("link", { name: /^Runway ends \d+ \w+ · \d+ weeks left$/ }),
  ).toHaveAttribute("href", "/profile?open=runway#runway");
  await expect(page.getByRole("link", { name: "Skill map" })).toBeHidden();

  await send(page, "POST", "/profile/custom-skills", { name: "Zig", level: "Beginner", years: 1 });
  const { id } = await send<{ id: number }>(page, "POST", "/roadmaps", {
    template_id: "python-backend",
  });
  await page.goto("");

  await expect(page).toHaveURL(new RegExp(`/roadmaps/${id}$`)); // home is the active roadmap
  const roadmap = page.getByRole("link", { name: "My roadmap · Python backend" });
  await expect(roadmap).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("link", { name: "Skill map" })).toBeVisible();
  await expect(
    page.getByRole("link", { name: /^Learning deadline .* · (on track|behind)$/ }),
  ).toHaveAttribute("href", `/roadmaps/${id}#learning-deadline`);
  await expectGoodPage(page);
});

test("opening a page moves the keyboard to its content", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");

  await page.getByRole("link", { name: "Your account" }).click();

  await expect(page.getByRole("heading", { name: "Your account" })).toBeVisible();
  await expect(page).toHaveTitle("Your account · Waystack");
  await expect(page.getByRole("main")).toBeFocused();
});

test("an address that does not exist says so", async ({ page }) => {
  await signInAsNew(page);

  await page.goto("no/such/page");

  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await expectGoodPage(page);
});

test("a list that cannot be read says why and can be tried again", async ({ page }) => {
  let down = true;
  await page.route("**/api/v1/developers", (route) => (down ? route.abort() : route.continue()));
  await page.goto("");
  await expect(page.getByRole("status").filter({ hasText: "Loading…" })).toBeVisible();

  await expect(page.getByRole("alert")).toContainText("Waystack does not answer.");
  await expectGoodPage(page);
  down = false;
  await page.getByRole("button", { name: "Try again" }).click();

  await expect(page.getByRole("alert")).toBeHidden();
});

/** The hosted site's session: the tests' app runs in local mode. */
async function onTheHostedSite(page: Page, opens: "nothing" | "account"): Promise<void> {
  const developer = opens === "nothing" ? null : { id: 1, display_name: "Ada Example" };
  await page.route("**/api/v1/session", (route) =>
    route.fulfill({ json: { mode: "hosted", csrf_token: "test-key", opens, developer } }),
  );
}

test("the hosted site asks a visitor to sign in", async ({ page }) => {
  await onTheHostedSite(page, "nothing");
  await page.goto("roadmaps/3");

  await expect(page.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/auth/login");
  await expect(picker(page)).toBeHidden();
  await expectGoodPage(page);
});

test("someone whose email is refused opens only their account page", async ({ page }) => {
  await onTheHostedSite(page, "account");
  await page.goto("profile");

  await expect(page).toHaveURL(/\/account$/);
  await expect(page.getByRole("navigation", { name: "Main" })).toBeHidden();
});

test("the website works under a strict content policy", async ({ page }) => {
  const refused: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Content Security Policy")) refused.push(message.text());
  });
  await page.route(/\/$/, async (route) => {
    const response = await route.fetch();
    const headers = { ...response.headers(), "content-security-policy": "default-src 'self'" };
    await route.fulfill({ response, headers });
  });

  await page.goto("");
  await expect(picker(page)).toBeVisible();

  expect(refused).toEqual([]);
});

test("an address opens its page, also when it is loaded again, with its place", async ({
  page,
}) => {
  await signInAsNew(page, "Maya Example");

  await page.goto("/profile?open=runway#runway");
  await page.reload();

  await expect(page.getByRole("button", { name: "Save runway" })).toBeInViewport();
  await expect(page).toHaveURL("/profile?open=runway#runway");
});

test("an address from when the website was at /app opens the page, with its place", async ({
  page,
}) => {
  await signInAsNew(page, "Maya Example");
  const { id } = await send<{ id: number }>(page, "POST", "/roadmaps", {
    template_id: "python-backend",
  });

  await page.goto(`/app/roadmaps/${id}#learning-deadline`);

  await expect(page).toHaveURL(`/roadmaps/${id}#learning-deadline`);
  await expect(page.getByRole("heading", { name: "Python backend" }).first()).toBeVisible();
});

test("an unknown address says so and leads on", async ({ page }) => {
  await signInAsNew(page, "Maya Example");

  const answer = await page.goto("/no/such/page");

  expect(answer?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await expectGoodPage(page);
});
