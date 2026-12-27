import { expect, type Page, test } from "@playwright/test";
import type { PathOut } from "../src/api/generated/model";
import {
  afterNextFrames,
  changesFrom,
  clickTwice,
  expectGoodPage,
  readAgain,
  recordText,
  send,
  signal,
  signInAsNew,
  stayOnPage,
} from "./helpers";
import { WITH_MARKET, WITHOUT_SEARCH } from "./sites";

const open = (page: Page, roadmapId: number) => page.goto(`roadmaps/${roadmapId}`);

const section = (page: Page, name: string) => page.getByRole("region", { name });
const market = (page: Page) => section(page, "Market demand");
const needs = (page: Page) => section(page, "Product needs");
const stepNames = (page: Page) =>
  page.getByRole("list", { name: "Steps" }).getByRole("heading", { level: 3 });
const firstStep = (page: Page) => stepNames(page).first();
const refresh = (page: Page) => market(page).getByRole("button", { name: "Refresh market data" });
const aiNotice = (page: Page) => page.getByText("AI is unavailable right now");
const deadline = (page: Page, state: string) =>
  page.getByRole("link", { name: new RegExp(`^Learning deadline .* · ${state}$`) });

/** Everything but the checks, which are paid. */
const OTHER_CHANGES = /enrichment$|target-domain$|description$/;

interface Roadmap {
  id: number;
}

const roleRoadmap = (page: Page, more = {}) =>
  send<Roadmap>(page, "POST", "/roadmaps", { template_id: "python-backend", ...more });
const projectRoadmap = (page: Page) =>
  send<Roadmap>(page, "POST", "/roadmaps/free-text", {
    goal: "A booking app with a FastAPI backend",
    goal_type: "project",
  });

/** Holds the answer to the next check until `answer()`; `asked` once the page has asked. */
async function heldBack(page: Page, address: string) {
  const [asked, mayAnswer] = [signal(), signal()];
  await page.route(address, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    asked.give();
    await mayAnswer.given;
    await route.continue();
  });
  return { asked: asked.given, answer: mayAnswer.give };
}

test.describe("with a job market and AI", () => {
  test.use(WITH_MARKET);

  test("a step that the AI reviewed as done says so, also in its path version", async ({
    page,
  }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    const { next_step_id } = await send<PathOut>(page, "GET", `/roadmaps/${id}/path`);
    const text = "I made a repository, two branches and a merge.";
    await send(page, "POST", `/roadmaps/${id}/steps/${next_step_id}/evidence`, { text });
    await open(page, id);
    await expect(market(page)).toContainText("26 posts kept"); // all is loaded

    await firstStep(page).click();

    await expect(firstStep(page).getByText("Done", { exact: true })).toBeVisible();
    await expect(page.getByText("Reviewed: done")).toBeVisible();
    await expectGoodPage(page);

    await page.goto(`roadmaps/${id}/versions/2`);
    await expect(section(page, "Steps").getByText("Done", { exact: true })).toBeVisible();
    await expectGoodPage(page);
  });

  for (const [name, title] of [
    ["market", "Market demand"],
    ["version-history", "Version history"],
  ] as const) {
    test(`a link to #${name} keeps its place while the page loads, until the person scrolls`, async ({
      page,
    }) => {
      await signInAsNew(page);
      const { id } = await roleRoadmap(page);
      await send(page, "GET", `/roadmaps/${id}/path`);
      await send(page, "POST", `/roadmaps/${id}/gap/additions`, {
        name: "Rust",
        level: "Beginner",
      });
      const check = await heldBack(page, "**/market");
      await page.goto(`roadmaps/${id}#${name}`);
      await check.asked;
      const heading = page.getByRole("heading", { name: title });
      await expect(heading).toBeInViewport();

      check.answer();

      await expect(market(page)).toContainText("26 posts kept");
      await expect(heading).toBeInViewport();

      await page.mouse.move(100, 400);
      await page.mouse.wheel(0, -10_000);
      await expect(page.getByRole("banner")).toBeInViewport();
      await page.evaluate(() => {
        const late = document.createElement("div");
        late.style.height = "500px";
        document.querySelector("main")?.append(late);
      });
      await afterNextFrames(page);
      await expect(page.getByRole("banner")).toBeInViewport();
    });
  }

  test("the first check runs by itself, once, and its order reaches the path and the header (#208)", async ({
    page,
  }) => {
    await signInAsNew(page);
    await send(page, "PUT", "/profile/runway", { duration: "50 months" });
    const { id } = await roleRoadmap(page);
    const checks = changesFrom(page, OTHER_CHANGES);
    const { asked, answer } = await heldBack(page, "**/market");
    await open(page, id);
    await asked;
    await expect(market(page).getByText("Checking the job market…")).toBeVisible();
    await expect(firstStep(page)).toHaveText(/1\. Git\b/);
    await expect(deadline(page, "on track")).toBeVisible();
    await expectGoodPage(page);
    await send(page, "PUT", "/profile/runway", { duration: "10 weeks" }); // in another tab

    answer();

    await expect(
      market(page).getByText("Your path follows how often each skill is asked for."),
    ).toBeVisible();
    await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
    await expect(deadline(page, "behind")).toBeVisible();
    await expect(aiNotice(page)).toBeHidden();
    await expect(market(page).getByText("26 posts kept.")).toBeVisible();
    await expect(market(page).getByRole("row", { name: /^Docker 21 0 21 81%$/ })).toBeVisible();
    await expect(market(page).getByText("in 16 posts · demand 62%")).toBeVisible();
    await expectGoodPage(page);
    await page.reload();
    await expect(refresh(page)).toBeVisible();
    expect(checks).toHaveLength(1); // opening the page again searches nothing
  });

  test("a click checks again; a second one while it runs does nothing", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    const checks = changesFrom(page, OTHER_CHANGES);
    const { asked, answer } = await heldBack(page, "**/market");

    await refresh(page).focus();
    await page.keyboard.press("Enter");
    await asked;
    await expect(market(page).getByText("Searching recent job posts…")).toBeVisible();
    await page.keyboard.press("Enter");
    answer();

    await expect(market(page).getByText("Searching recent job posts…")).toBeHidden();
    await expect(refresh(page)).toBeFocused();
    expect(checks).toHaveLength(1);
  });

  test("a failed search says so, keeps the order and is not tried again by itself", async ({
    page,
  }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page, { target_domain: "gaming" });
    const checks = changesFrom(page, OTHER_CHANGES);
    await open(page, id);

    await expect(aiNotice(page)).toBeVisible();
    await expect(page.getByText("Reason: search unavailable.")).toBeVisible();
    await expect(market(page).getByText("The job market could not be checked yet.")).toBeVisible();
    await expect(firstStep(page)).toHaveText(/1\. Git\b/);
    await expectGoodPage(page);
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange"))); // read again
    expect(checks).toHaveLength(1);

    await market(page).getByRole("button", { name: "Retry market search" }).click();
    await expect.poll(() => checks.length).toBe(2);
  });

  test("removing a company after a failed search pays for no other one", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page, { target_domain: "gaming" });
    for (const name of ["Alpha", "Beta"]) {
      await send(page, "POST", `/roadmaps/${id}/target-companies`, { name });
    }
    const checks = changesFrom(page, /enrichment$|target-companies\/\d+$/);
    await open(page, id);
    await expect(market(page).getByText("The job market could not be checked yet.")).toBeVisible();

    await market(page).getByRole("button", { name: "Remove Alpha" }).click();
    await expect(market(page).getByText("Alpha")).toBeHidden();
    await readAgain(page, `**/api/v1/roadmaps/${id}/market`);
    expect(checks).toEqual([`POST /roadmaps/${id}/market`]);

    await market(page).getByLabel("Company (up to 5)").fill("Gamma"); // a new one is searched
    await page.keyboard.press("Enter");
    await expect.poll(() => checks.filter((check) => check.endsWith("/market")).length).toBe(2);
  });

  test("another target domain is checked by itself", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    await expect(refresh(page)).toBeVisible();
    await send(page, "PUT", `/roadmaps/${id}/target-domain`, { target_domain: "fintech" });

    const check = page.waitForRequest(
      (request) => request.method() === "POST" && request.url().endsWith("/market"),
    );
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
    await check;

    await expect(market(page).getByText("Python backend fintech remote")).toBeVisible();
  });

  for (const late of ["the roadmap", "the market"]) {
    test(`a new target domain is checked once, also when ${late} is read late`, async ({
      page,
    }) => {
      await signInAsNew(page);
      const { id } = await roleRoadmap(page);
      for (const name of ["Alpha", "Beta"]) {
        await send(page, "POST", `/roadmaps/${id}/target-companies`, { name, domain: "gaming" });
      }
      await send(page, "POST", `/roadmaps/${id}/market`);
      await open(page, id);
      await expect(refresh(page)).toBeVisible();
      const checks = changesFrom(page, OTHER_CHANGES);
      // Held back until the other one is on screen.
      const address = `**/api/v1/roadmaps/${id}${late === "the market" ? "/market" : ""}`;
      const { given: mayAnswer, give: release } = signal();
      await page.route(address, async (route) => {
        if (route.request().method() === "GET") await mayAnswer;
        await route.continue();
      });
      const other = `**/api/v1/roadmaps/${id}${late === "the market" ? "" : "/market"}`;
      const read = page.waitForResponse(
        (response) =>
          response.request().method() === "GET" &&
          new URL(response.url()).pathname === other.slice(2),
      );
      const checked = page.waitForResponse(
        (response) => response.request().method() === "POST" && response.url().endsWith("/market"),
      );

      await market(page).getByRole("button", { name: "Use gaming as target domain" }).click();
      await (await read).finished();
      if (late === "the roadmap") await checked; // the market alone says what to check
      release();
      await checked;

      await expect(aiNotice(page)).toBeVisible();
      await expect(market(page).getByRole("button", { name: "Refresh market data" })).toBeVisible();
      await expect(market(page).getByText("in gaming", { exact: false }).first()).toBeVisible();
      await readAgain(page, `**/api/v1/roadmaps/${id}/market`);
      expect(checks).toHaveLength(1);
    });
  }

  test("the minimum sample decides whether the market orders the path", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
    const minimum = market(page).getByLabel("Minimum posts (10 to 50) · our default");
    await expect(minimum).toHaveValue("20");

    await minimum.fill("40");
    await page.keyboard.press("Enter");

    await expect(market(page).getByText("Your path keeps the template's priority.")).toBeVisible();
    await expect(market(page).getByText(/^Only 26 posts were found/)).toBeVisible();
    await expect(market(page).getByLabel("Minimum posts (10 to 50)", { exact: true })).toHaveValue(
      "40",
    );
    await expect(firstStep(page)).toHaveText(/1\. Git\b/);
    await expect(aiNotice(page)).toBeHidden();
    await expectGoodPage(page);
  });

  test("a suggestion joins the gap only by a click", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    const redis = stepNames(page).filter({ hasText: "Redis" });
    await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
    await expect(redis).toHaveCount(0);

    await market(page).getByRole("button", { name: "Add to gap at Beginner: Redis" }).focus();
    await page.keyboard.press("Enter");

    await expect(redis).toHaveCount(1);
    await expect(market(page).getByText("Often asked for, outside your goal")).toBeHidden();
    await expect(page.locator("body")).not.toBeFocused();
  });

  test("an added suggestion turns the header to behind by itself, as the roadmap says", async ({
    page,
  }) => {
    await signInAsNew(page);
    await send(page, "PUT", "/profile/runway", { duration: "50 weeks" });
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    await expect(deadline(page, "on track")).toBeVisible();
    const summary = section(page, "Summary");
    await expect(summary.getByText(/^On track for your learning deadline/)).toBeVisible();

    await market(page).getByRole("button", { name: "Add to gap at Beginner: Redis" }).click();

    await expect(deadline(page, "behind")).toBeVisible();
    await expect(summary.getByText(/^Behind your learning deadline/)).toBeVisible();
    await expect(section(page, "What changed")).toContainText(/added\s*Redis/);
    await expect(stepNames(page).filter({ hasText: "Redis" })).toHaveCount(1);
  });

  test("the summary's link leads to the market", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await open(page, id);
    await expect(refresh(page)).toBeVisible();

    await page.getByRole("link", { name: "Market", exact: true }).focus();
    await page.keyboard.press("Enter");

    await expect(page.getByRole("heading", { name: "Market demand" })).toBeInViewport();
  });

  test("a refused suggestion says why in its own row", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    await page.route("**/additions", (route) =>
      route.fulfill({
        status: 409,
        json: {
          type: "urn:waystack:problem:too-many-steps",
          title: "The path would grow past its step limit",
          status: 409,
          detail: "The path would get too long.",
        },
      }),
    );

    await market(page).getByRole("button", { name: "Add to gap at Beginner: Redis" }).click();

    await expect(
      market(page).getByRole("listitem").filter({ hasText: "Redis" }).getByRole("alert"),
    ).toHaveText("The path would get too long.");
  });

  test("target companies are searched when added, up to five, and removed", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    const company = market(page).getByLabel("Company (up to 5)");

    await company.fill("CareLink");
    await market(page).getByLabel("Its job board (optional)").fill("https://evil.example.com/x");
    await page.keyboard.press("Enter");
    await expect(market(page).getByRole("alert")).toContainText("Enter a job-board address on");
    await expect(company).toHaveValue("CareLink");
    await expectGoodPage(page);
    await market(page).getByLabel("Its job board (optional)").fill("");
    await market(page).getByLabel("Its domain (optional)").fill("healthtech");
    await page.keyboard.press("Enter");

    const careLink = market(page).getByRole("listitem").filter({ hasText: "CareLink" }).first();
    await expect(careLink).toContainText("healthtech · 2 current posts");
    await expect(careLink).toContainText("Asks for: Docker (2)");
    await expect(company).toHaveValue("");

    await company.fill("Nocturne"); // its own search fails, the others don't
    await market(page).getByRole("button", { name: "Add company" }).click();
    await expect(market(page).getByRole("listitem").filter({ hasText: "Nocturne" })).toContainText(
      "could not search its hiring pages",
    );
    await expect(aiNotice(page)).toBeVisible();
    await expectGoodPage(page);

    for (const name of ["Alpha", "Beta", "Gamma"]) {
      await send(page, "POST", `/roadmaps/${id}/target-companies`, { name });
    }
    await page.reload();
    await expect(market(page).getByText("Gamma")).toBeVisible();
    await expect(company).toBeHidden(); // five
    await market(page).getByRole("button", { name: "Remove Gamma" }).click();
    await expect(company).toBeVisible();
  });

  test("a domain that the target companies share is offered as target domain", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    for (const name of ["Alpha", "Beta"]) {
      await send(page, "POST", `/roadmaps/${id}/target-companies`, { name, domain: "healthtech" });
    }
    await open(page, id);

    await market(page).getByRole("button", { name: "Use healthtech as target domain" }).click();

    await expect(market(page).getByText("for Python backend in healthtech")).toBeVisible();
    await expect(market(page).getByText("Your target companies share")).toBeHidden();
  });

  test("a project's needs are ranked by themselves, and their order reaches the path and the header (#208)", async ({
    page,
  }) => {
    await signInAsNew(page);
    await send(page, "PUT", "/profile/runway", { duration: "50 months" });
    const { id } = await projectRoadmap(page);
    const { asked, answer } = await heldBack(page, "**/product-needs");
    await open(page, id);
    await asked;
    await expect(needs(page).getByText("Ranking what your project needs first…")).toBeVisible();
    await expect(deadline(page, "on track")).toBeVisible();
    const before = await firstStep(page).textContent();
    expect(before).not.toContain("Docker");
    await send(page, "PUT", "/profile/runway", { duration: "5 weeks" }); // in another tab

    answer();

    await expect(needs(page).getByRole("listitem").first()).toHaveText("Docker");
    await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
    await expect(deadline(page, "behind")).toBeVisible();
    await expect(needs(page).getByText("Your project also needs, outside your goal")).toBeVisible();
    await expect(needs(page).getByText("custom skill", { exact: true })).toBeVisible();
    await expect(aiNotice(page)).toBeHidden();
    await expect(market(page)).toBeHidden();
    await expectGoodPage(page);
  });

  test("another project description is ranked again by itself", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await projectRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/product-needs`);
    await open(page, id);
    const project = needs(page).getByLabel("Your project");
    const ranked = changesFrom(page, OTHER_CHANGES);
    const { asked, answer } = await heldBack(page, "**/product-needs");

    await project.fill("A shop for bicycles");
    await page.keyboard.press("Enter");
    await asked;
    await expect(needs(page).getByText("Ranking what your project needs first…")).toBeVisible();
    answer();

    await expect(
      needs(page).getByRole("button", { name: "Rank product needs again" }),
    ).toBeVisible();
    await expect(project).toHaveValue("A shop for bicycles");
    await readAgain(page, `**/api/v1/roadmaps/${id}/product-needs`);
    expect(ranked).toHaveLength(1);
  });

  test("a role in one's own words has no market section", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await send<Roadmap>(page, "POST", "/roadmaps/free-text", {
      goal: "Become an astronomer",
      goal_type: "role",
    });
    const asked: string[] = [];
    page.on("request", (request) => {
      if (/(market|product-needs)$/.test(request.url())) asked.push(request.url());
    });
    await open(page, id);

    await expect(firstStep(page)).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Loading…" })).toBeHidden();
    await expect(market(page)).toBeHidden();
    await expect(page.getByRole("alert")).toBeHidden();

    const changes = await recordText(page, "#market");
    await readAgain(page, `**/api/v1/roadmaps/${id}/path`);
    expect(await changes()).toEqual([]); // not even for a moment
    expect(asked).toEqual([]);
    await expect(page.getByRole("navigation", { name: "Sections" })).not.toContainText("Market");
  });
});

// --- The AI's step texts, after the check -----------------------------------------------------------

const texts = (page: Page) =>
  changesFrom(page, /market$|product-needs$|description$|target-domain$/);
const isWritten = (page: Page) =>
  expect(page.getByText("Use it in a small project.").first()).toBeVisible();

test.describe("the AI's step texts are paid for once", () => {
  test.use(WITH_MARKET);

  for (const [what, make, address] of [
    ["market", roleRoadmap, "market"],
    ["product needs", projectRoadmap, "product-needs"],
  ] as const) {
    test(`when the ${what} answer late, they are asked for after the check`, async ({ page }) => {
      await signInAsNew(page);
      const { id } = await make(page);
      const asked = texts(page);
      const check = await heldBack(page, `**/roadmaps/${id}/${address}`);
      await open(page, id);
      await check.asked;
      await expect(firstStep(page)).toBeVisible();
      await afterNextFrames(page);
      expect(asked).toEqual([]);
      await expect(
        page.getByText("AI writes your steps next… you can keep working."),
      ).toBeVisible();
      await expect(page.getByText("AI is writing your steps")).toBeHidden(); // it does not yet

      check.answer();

      await isWritten(page);
      await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
      expect(asked).toEqual([`POST /roadmaps/${id}/path/enrichment`]);
    });

    test(`when it is not known yet whether the ${what} need a check, they wait too`, async ({
      page,
    }) => {
      await signInAsNew(page);
      const { id } = await make(page);
      const asked = texts(page);
      const { given, give } = signal();
      await page.route(`**/roadmaps/${id}/${address}`, async (route) => {
        if (route.request().method() === "GET") await given;
        await route.fallback();
      });
      await open(page, id);
      await expect(firstStep(page)).toBeVisible();
      await afterNextFrames(page);
      expect(asked).toEqual([]);

      give();

      await isWritten(page);
      await expect(firstStep(page)).toHaveText(/1\. Docker\b/);
      expect(asked).toHaveLength(1);
    });
  }

  test("when the check fails, they are still written, once", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page, { target_domain: "gaming" });
    const asked = texts(page);
    await open(page, id);

    await isWritten(page);
    await expect(page.getByText("Reason: search unavailable.")).toBeVisible();
    await expect(firstStep(page)).toHaveText(/1\. Git\b/);
    expect(asked).toHaveLength(1);
  });

  test("when the check gets no answer, they are still written, once", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    const asked = texts(page);
    await page.route(`**/roadmaps/${id}/market`, (route) =>
      route.request().method() === "POST" ? route.abort() : route.fallback(),
    );
    await open(page, id);

    await isWritten(page);
    expect(asked).toHaveLength(1);
  });

  test("when nothing needs a check, they are asked for at once", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    const asked = texts(page);
    const checks = changesFrom(page, OTHER_CHANGES);
    await open(page, id);

    await isWritten(page);
    expect(asked).toHaveLength(1);
    expect(checks).toEqual([]);
  });

  for (const [what, make, change] of [
    ["target domain", roleRoadmap, "domain"],
    ["project description", projectRoadmap, "description"],
  ] as const) {
    test(`another ${what} asks for them after its check, not before`, async ({ page }) => {
      await signInAsNew(page);
      const { id } = await make(page);
      const address = change === "domain" ? "market" : "product-needs";
      await send(page, "POST", `/roadmaps/${id}/${address}`);
      await open(page, id);
      await isWritten(page);
      const order: string[] = [];
      page.on("request", (request) => {
        if (request.method() === "POST") order.push(request.url().split("/").at(-1) ?? "");
      });
      const check = await heldBack(page, `**/roadmaps/${id}/${address}`);

      const field = page.getByLabel(change === "domain" ? /^Target domain/ : "Your project");
      await field.fill(change === "domain" ? "fintech" : "A shop for bicycles");
      await field.press("Enter");
      await check.asked;
      await afterNextFrames(page);
      expect(order).toEqual([address]);
      check.answer();

      await expect(page.getByText(/^(Checking the job market|Ranking what your)/)).toBeHidden();
      await isWritten(page);
      expect(order.filter((name) => name === address)).toHaveLength(1);
      expect(order.filter((name) => name === "enrichment").length).toBeLessThanOrEqual(1);
    });
  }

  test("a check that is clicked for while they are written pays for no version twice", async ({
    page,
  }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    const asked = texts(page);
    const writing = await heldBack(page, "**/path/enrichment");
    await open(page, id);
    await writing.asked;

    await refresh(page).click();
    await expect(market(page).getByText("Searching recent job posts…")).toBeVisible();
    await expect(market(page).getByText("Searching recent job posts…")).toBeHidden();
    expect(asked).toHaveLength(1);
    writing.answer();

    await isWritten(page);
    const { version } = await send<{ version: number }>(page, "GET", `/roadmaps/${id}/path`);
    expect(asked.length).toBeLessThanOrEqual(version);
    expect(asked).toHaveLength(1); // the check changed nothing, so it is the same version
  });
});

// --- What is typed, and quick clicks -----------------------------------------------------------------

test.describe("what is typed for the market", () => {
  test.use(WITH_MARKET);

  const question = (page: Page) => page.getByRole("dialog", { name: "Leave without saving?" });
  const leave = (page: Page) => page.getByRole("link", { name: "Skill profile" }).click();

  test("a company being typed is asked about, and survives the change of another", async ({
    page,
  }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/target-companies`, { name: "Alpha" });
    await open(page, id);
    await expect(refresh(page)).toBeVisible();
    const company = market(page).getByLabel("Company (up to 5)");
    await company.fill("CareLink");

    await market(page).getByRole("button", { name: "Remove Alpha" }).click();
    await expect(market(page).getByRole("button", { name: "Remove Alpha" })).toBeHidden();
    await expect(company).toHaveValue("CareLink");
    await leave(page);
    await expect(question(page)).toBeVisible();
    await stayOnPage(page);
    await expect(company).toHaveValue("CareLink");

    await company.press("Enter");
    await expect(company).toHaveValue("");
    await leave(page);
    await expect(page).toHaveURL(/\/profile$/);
  });

  test("a target domain being typed is asked about until it is saved", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await open(page, id);
    const domain = page.getByLabel(/^Target domain/);
    await expect(refresh(page)).toBeVisible();
    await domain.fill("fintech");
    await leave(page);
    await expect(question(page)).toBeVisible();
    await stayOnPage(page);

    await domain.press("Enter");
    await expect(market(page).getByText("in fintech", { exact: false }).first()).toBeVisible();
    await expect(domain).toHaveValue("fintech");
    await leave(page);
    await expect(page).toHaveURL(/\/profile$/);
  });

  test("a typed target domain that another button stores is not asked about", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    for (const name of ["Alpha", "Beta"]) {
      await send(page, "POST", `/roadmaps/${id}/target-companies`, { name, domain: "healthtech" });
    }
    await open(page, id);
    await expect(refresh(page)).toBeVisible();
    const domain = page.getByLabel(/^Target domain/);
    await domain.fill("healthtech");

    await market(page).getByRole("button", { name: "Use healthtech as target domain" }).click();
    await expect(market(page).getByText("for Python backend in healthtech")).toBeVisible();
    await expect(refresh(page)).toBeVisible();
    await leave(page);

    await expect(page).toHaveURL(/\/profile$/);
  });

  test("a project description being typed is asked about until it is saved", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await projectRoadmap(page);
    await open(page, id);
    const project = needs(page).getByLabel("Your project");
    await expect(
      needs(page).getByRole("button", { name: "Rank product needs again" }),
    ).toBeVisible();
    await project.fill("A shop for bicycles");
    await leave(page);
    await expect(question(page)).toBeVisible();
    await stayOnPage(page);

    const ranked = page.waitForResponse(
      (answer) => answer.request().method() === "POST" && answer.url().endsWith("/product-needs"),
    );
    await project.press("Enter");
    await ranked; // its own check, which comes once the text is saved
    await expect(project).toHaveValue("A shop for bicycles");
    await leave(page);
    await expect(page).toHaveURL(/\/profile$/);
  });

  test("two clicks at once pay or change once", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await send(page, "POST", `/roadmaps/${id}/target-companies`, { name: "Alpha" });
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    await isWritten(page);
    const changes = changesFrom(page, /enrichment$/);
    const url = `/roadmaps/${id}`;

    await clickTwice(refresh(page));
    await expect(refresh(page)).toBeEnabled();
    await expect.poll(() => changes).toEqual([`POST ${url}/market`]);
    await expect(market(page).getByText("Searching recent job posts…")).toBeHidden();
    await clickTwice(market(page).getByRole("button", { name: "Add to gap at Beginner: Redis" }));
    await expect(stepNames(page).filter({ hasText: "Redis" })).toHaveCount(1);
    await clickTwice(market(page).getByRole("button", { name: "Remove Alpha" }));
    await expect(market(page).getByRole("button", { name: "Remove Alpha" })).toBeHidden();
    await market(page).getByLabel("Company (up to 5)").fill("CareLink");
    await clickTwice(market(page).getByRole("button", { name: "Add company" }));
    await expect(market(page).getByText("2 current posts")).toBeVisible();

    expect(changes.map((change) => change.replace(/\d+$/, "N"))).toEqual([
      `POST ${url}/market`,
      `POST ${url}/gap/additions`,
      `DELETE ${url}/target-companies/N`,
      `POST ${url}/target-companies`,
      `POST ${url}/market`, // by itself, for the new company
    ]);
  });
});

test.describe("without a search key", () => {
  test.use(WITHOUT_SEARCH);

  test("a quiet line says that the search is off, not the AI notice", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    const checks = changesFrom(page, OTHER_CHANGES);
    await open(page, id);

    await expect(
      market(page).getByText("Job market search is off: set TAVILY_API_KEY to turn it on."),
    ).toBeVisible();
    await expect(market(page).getByText("Target company search is off")).toBeVisible();
    await expect(refresh(page)).toBeHidden();
    await expect(market(page).getByRole("button", { name: "Retry market search" })).toBeHidden();
    await expect(aiNotice(page)).toBeHidden();
    await expectGoodPage(page);
    expect(checks).toHaveLength(0);
  });
});

test("with the AI off, a ranking that failed says so and offers another try", async ({ page }) => {
  await signInAsNew(page);
  const { id } = await projectRoadmap(page);
  await open(page, id);

  await expect(aiNotice(page)).toBeVisible();
  await expect(
    needs(page).getByText("Your project's needs could not be ranked yet."),
  ).toBeVisible();
  await expect(needs(page).getByRole("button", { name: "Rank them again" })).toBeVisible();
  await expectGoodPage(page);
});
