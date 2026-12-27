import { expect, type Page, test } from "@playwright/test";
import { expectGoodPage, readAgain, recordText, send, signInAsNew } from "./helpers";
import { WITH_MARKET, WITHOUT_KEYS } from "./sites";

// Until the roadmap page shows the market: a page of the tests' own (`parts/main.tsx`).
const open = (page: Page, roadmapId: number) => page.goto(`parts/market/${roadmapId}`);

const section = (page: Page, name: string) => page.getByRole("region", { name });
const market = (page: Page) => section(page, "Market demand");
const needs = (page: Page) => section(page, "Product needs");
const firstStep = (page: Page) => section(page, "Learning path").getByRole("listitem").first();
const refresh = (page: Page) => market(page).getByRole("button", { name: "Refresh market data" });
const aiNotice = (page: Page) => page.getByText("AI is unavailable right now");
const deadline = (page: Page, state: string) =>
  page.getByRole("link", { name: new RegExp(`^Learning deadline .* · ${state}$`) });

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
  let answer = () => {};
  const mayAnswer = new Promise<void>((resolve) => {
    answer = resolve;
  });
  let ask = () => {};
  const asked = new Promise<void>((resolve) => {
    ask = resolve;
  });
  await page.route(address, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    ask();
    await mayAnswer;
    await route.continue();
  });
  return { asked, answer };
}

test.describe("with a job market and AI", () => {
  test.use(WITH_MARKET);

  test("the first check runs by itself, once, and its order reaches the path and the header (#208)", async ({
    page,
  }) => {
    await signInAsNew(page);
    await send(page, "PUT", "/profile/runway", { duration: "50 months" });
    const { id } = await roleRoadmap(page);
    const checks: string[] = [];
    page.on("request", (request) => {
      if (request.method() === "POST") checks.push(request.url());
    });
    const { asked, answer } = await heldBack(page, "**/market");
    await open(page, id);
    await asked;
    await expect(market(page).getByText("Checking the job market…")).toBeVisible();
    await expect(firstStep(page)).toHaveText("Git");
    await expect(deadline(page, "on track")).toBeVisible();
    await expectGoodPage(page);
    await send(page, "PUT", "/profile/runway", { duration: "10 weeks" }); // in another tab

    answer();

    await expect(
      market(page).getByText("Your path follows how often each skill is asked for."),
    ).toBeVisible();
    await expect(firstStep(page)).toHaveText("Docker");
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
    let checks = 0;
    page.on("request", (request) => {
      if (request.method() === "POST") checks += 1;
    });
    const { asked, answer } = await heldBack(page, "**/market");

    await refresh(page).focus();
    await page.keyboard.press("Enter");
    await asked;
    await expect(market(page).getByText("Searching recent job posts…")).toBeVisible();
    await page.keyboard.press("Enter");
    answer();

    await expect(market(page).getByText("Searching recent job posts…")).toBeHidden();
    await expect(refresh(page)).toBeFocused();
    expect(checks).toBe(1);
  });

  test("a failed search says so, keeps the order and is not tried again by itself", async ({
    page,
  }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page, { target_domain: "gaming" });
    let checks = 0;
    page.on("request", (request) => {
      if (request.method() === "POST") checks += 1;
    });
    await open(page, id);

    await expect(aiNotice(page)).toBeVisible();
    await expect(page.getByText("Reason: search unavailable.")).toBeVisible();
    await expect(market(page).getByText("The job market could not be checked yet.")).toBeVisible();
    await expect(firstStep(page)).toHaveText("Git");
    await expectGoodPage(page);
    await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange"))); // read again
    expect(checks).toBe(1);

    await market(page).getByRole("button", { name: "Retry market search" }).click();
    await expect.poll(() => checks).toBe(2);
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
      const checks: string[] = [];
      page.on("request", (request) => {
        if (request.method() === "POST") checks.push(request.url());
      });
      // Held back until the other one is on screen.
      const address = `**/api/v1/roadmaps/${id}${late === "the market" ? "/market" : ""}`;
      let release = () => {};
      const mayAnswer = new Promise<void>((resolve) => {
        release = resolve;
      });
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
    await expect(firstStep(page)).toHaveText("Docker");
    const minimum = market(page).getByLabel("Minimum posts (10 to 50) · our default");
    await expect(minimum).toHaveValue("20");

    await minimum.fill("40");
    await page.keyboard.press("Enter");

    await expect(market(page).getByText("Your path keeps the template's priority.")).toBeVisible();
    await expect(market(page).getByText(/^Only 26 posts were found/)).toBeVisible();
    await expect(market(page).getByLabel("Minimum posts (10 to 50)", { exact: true })).toHaveValue(
      "40",
    );
    await expect(firstStep(page)).toHaveText("Git");
    await expect(aiNotice(page)).toBeHidden();
    await expectGoodPage(page);
  });

  test("a suggestion joins the gap only by a click", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    await send(page, "POST", `/roadmaps/${id}/market`);
    await open(page, id);
    const path = section(page, "Learning path");
    await expect(firstStep(page)).toHaveText("Docker");
    await expect(path.getByText("Redis")).toBeHidden();

    await market(page).getByRole("button", { name: "Add to gap at Beginner: Redis" }).focus();
    await page.keyboard.press("Enter");

    await expect(path.getByText("Redis")).toBeVisible();
    await expect(market(page).getByText("Often asked for, outside your goal")).toBeHidden();
    await expect(page.locator("body")).not.toBeFocused();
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
    expect(before).not.toBe("Docker");
    await send(page, "PUT", "/profile/runway", { duration: "5 weeks" }); // in another tab

    answer();

    await expect(needs(page).getByRole("listitem").first()).toHaveText("Docker");
    await expect(firstStep(page)).toHaveText("Docker");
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
    let ranked = 0;
    page.on("request", (request) => {
      if (request.method() === "POST") ranked += 1;
    });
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
    expect(ranked).toBe(1);
  });

  test("a role in one's own words has no market section", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await send<Roadmap>(page, "POST", "/roadmaps/free-text", {
      goal: "Become an astronomer",
      goal_type: "role",
    });
    const asked = page.waitForResponse("**/market");
    await open(page, id);

    expect((await asked).status()).toBe(404);
    await expect(firstStep(page)).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Loading…" })).toBeHidden();
    await expect(market(page)).toBeHidden();
    await expect(page.getByRole("alert")).toBeHidden();

    const changes = await recordText(page, "#market");
    await readAgain(page, `**/api/v1/roadmaps/${id}/market`);
    expect(await changes()).toEqual([]); // not even for a moment
  });
});

test.describe("without a search key, with the AI off", () => {
  test.use(WITHOUT_KEYS);

  test("a quiet line says that the search is off, not the AI notice", async ({ page }) => {
    await signInAsNew(page);
    const { id } = await roleRoadmap(page);
    let checks = 0;
    page.on("request", (request) => {
      if (request.method() === "POST") checks += 1;
    });
    await open(page, id);

    await expect(
      market(page).getByText("Job market search is off: set TAVILY_API_KEY to turn it on."),
    ).toBeVisible();
    await expect(market(page).getByText("Target company search is off")).toBeVisible();
    await expect(refresh(page)).toBeHidden();
    await expect(market(page).getByRole("button", { name: "Retry market search" })).toBeHidden();
    await expect(aiNotice(page)).toBeHidden();
    await expectGoodPage(page);
    expect(checks).toBe(0);
  });

  test("a ranking that failed says so and offers another try", async ({ page }) => {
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
});
