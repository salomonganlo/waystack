import { expect, type Locator, type Page, type Route, test } from "@playwright/test";
import { expectGoodPage, send, signInAsNew } from "./helpers";

/** Goes to `target` with the Tab key alone, as someone without a mouse does. */
async function tabTo(page: Page, target: Locator): Promise<void> {
  await expect(target).toBeVisible();
  for (let presses = 0; presses < 150; presses++) {
    if (await target.evaluate((element) => element === document.activeElement)) return;
    await page.keyboard.press("Tab");
  }
  throw new Error("the Tab key never reaches it");
}

const skillRow = (page: Page, name: string) =>
  page.getByRole("region", { name: "Your skills" }).getByRole("listitem").filter({ hasText: name });
const section = (page: Page, heading: string) =>
  page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: heading, level: 3 }) })
    .last(); // the innermost: the card around it is a section too
const status = (page: Page, text: string) => page.getByRole("status").filter({ hasText: text });

const addSkill = (page: Page, name: string, level = "Intermediate") =>
  send(page, "POST", "/profile/custom-skills", { name, level, years: 2 });
const makeRoadmap = (page: Page, template_id: string) =>
  send<{ id: number }>(page, "POST", "/roadmaps", { template_id });

// --- 1.2 Add, edit and remove skills --------------------------------------------------------

test("skills are added, changed and removed by keyboard alone", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await expect(page.getByText("No skills yet. Add your first one below.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "1 · Your skills" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "2 · Your goal" })).toBeVisible();
  await expectGoodPage(page);

  const graph = section(page, "Add a skill from the skill graph");
  await tabTo(page, graph.getByLabel("Search"));
  await page.keyboard.type("next");
  await expect(graph.getByRole("option", { name: "Next.js" })).toHaveCount(1);
  await expect(graph.getByRole("option", { name: "Python", exact: true })).toHaveCount(0);
  await page.keyboard.press("Tab");
  await page.keyboard.press("ArrowDown");
  await tabTo(page, graph.getByLabel("Years of experience"));
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("2");
  await page.keyboard.press("Enter");
  const next = skillRow(page, "Next.js");
  await expect(next).toContainText("manual");
  await expect(next.getByLabel("Years of")).toHaveValue("2");
  await expect(status(page, "Next.js is in your profile: Beginner, 2 years.")).toBeVisible();

  const years = next.getByLabel("Years of");
  await years.focus();
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("5");
  await tabTo(page, next.getByRole("button", { name: "Save" }));
  await page.keyboard.press("Enter");
  await expect(status(page, "Next.js saved.")).toBeVisible();
  await expect(next.getByRole("button", { name: "Save" })).toBeFocused();
  await expectGoodPage(page);
  await page.reload();
  await expect(years).toHaveValue("5");
  await expect(page.getByRole("heading", { name: "Skill profile" })).toBeVisible();

  await tabTo(page, next.getByRole("button", { name: "Remove" }));
  await page.keyboard.press("Enter");
  await expect(status(page, "Next.js removed.")).toBeVisible();
  await expect(next).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Your skills" })).toBeFocused();
  await page.reload();
  await expect(page.getByText("No skills yet.")).toBeVisible();
});

test("a level is changed in its row, and kept", async ({ page }) => {
  await signInAsNew(page);
  await addSkill(page, "Rust");
  await page.goto("profile");

  await page.getByLabel("Level of Rust").selectOption("Expert");
  await page.getByRole("button", { name: "Save Rust" }).click();
  await expect(status(page, "Rust saved.")).toBeVisible();

  await page.reload();
  await expect(page.getByLabel("Level of Rust")).toHaveValue("Expert");
});

test("a custom skill is added once, whatever its spelling, and never one of the graph", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto("profile");
  const custom = section(page, "Add a custom skill");

  await custom.getByLabel("Name").fill("Rust");
  await custom.getByRole("button", { name: "Add custom skill" }).click();
  await expect(skillRow(page, "Rust (custom)")).toHaveCount(1);
  await custom.getByLabel("Name").fill("  RUST ");
  await custom.getByLabel("Level").selectOption("Advanced");
  await custom.getByRole("button", { name: "Add custom skill" }).click();
  await expect(page.getByLabel("Level of Rust")).toHaveValue("Advanced");
  await expect(skillRow(page, "Rust")).toHaveCount(1);

  await custom.getByLabel("Name").fill("FastAPI");
  await custom.getByRole("button", { name: "Add custom skill" }).click();
  await expect(custom.getByRole("alert")).toHaveText(
    "FastAPI is in the skill graph as Python › FastAPI: add it from the skill graph instead.",
  );
  await expect(custom.getByLabel("Name")).toHaveAttribute("aria-invalid", "true");
  await expect(custom.getByLabel("Name")).toHaveValue("FastAPI");
  await expectGoodPage(page);
});

test("years that are not whole, or too many, are refused before anything is sent", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto("profile");
  const custom = section(page, "Add a custom skill");
  await custom.getByLabel("Name").fill("Rust");

  for (const years of ["1.5", "51"]) {
    await custom.getByLabel("Years of experience").fill(years);
    await custom.getByRole("button", { name: "Add custom skill" }).click();
    await expect(custom.locator("input:invalid")).toHaveCount(1);
    await expect(custom.getByLabel("Years of experience")).toBeFocused();
  }

  await expect(page.getByText("No skills yet.")).toBeVisible();
});

// --- 1.3 Import from GitHub -----------------------------------------------------------------

const clue = (repo: string) => ({ repo, signal: "language", detail: "Python is 80% of it" });
const newSkill = (name: string, skill_id: number | null = null) => ({
  skill_id,
  name,
  level: "Intermediate",
  years: 2,
  clues: [clue("shop"), clue("blog")],
  profile_skill: null,
});

/** Answers the import as GitHub would; the tests' app never reaches it. */
const onGitHub = (page: Page, answer: object) =>
  page.route("**/api/v1/profile/github-import", (route: Route) =>
    route.fulfill({ json: { repos_read: 9, detected: [], failure: null, ...answer } }),
  );

async function importFromGitHub(page: Page): Promise<void> {
  await page.getByLabel("GitHub username").fill("dev-example");
  await page.getByRole("button", { name: "Import" }).click();
}

test("detected skills are chosen and added by keyboard alone", async ({ page }) => {
  await signInAsNew(page);
  await onGitHub(page, { detected: [newSkill("Python", 75), newSkill("Rust"), newSkill("Zig")] });
  await page.goto("profile");

  await tabTo(page, page.getByLabel("GitHub username"));
  await page.keyboard.type("dev-example");
  await page.keyboard.press("Enter");
  const add = page.getByRole("button", { name: "Add the 3 selected skills" });
  await expect(add).toHaveCount(2); // above and below the list
  await expect(page.getByRole("list", { name: "Clues" }).first()).toContainText("shop: language");
  await expect(page.getByText("No skills yet.")).toBeVisible(); // nothing is added by itself
  await expectGoodPage(page);

  await tabTo(page, page.getByRole("button", { name: "Select all / none" }).first());
  await page.keyboard.press("Enter");
  await expect(page.getByRole("checkbox", { checked: true })).toHaveCount(0);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("checkbox", { checked: true })).toHaveCount(3);
  await tabTo(page, page.getByRole("checkbox", { name: "Zig" }));
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Add the 2 selected skills" })).toHaveCount(2);
  await page.getByLabel("Years of Rust").fill("6");
  await page.keyboard.press("Enter");

  const done = status(page, "2 skills added to your profile.");
  await expect(done).toBeFocused();
  await expect(page.getByLabel("Years of Rust")).toHaveValue("6");
  await expect(skillRow(page, "Rust")).toContainText("github");
  await expect(skillRow(page, "Python")).toHaveCount(1);
  await expect(skillRow(page, "Zig")).toHaveCount(0);
  await expectGoodPage(page);
});

test("a skill in the profile keeps its rating unless the suggested one is chosen", async ({
  page,
}) => {
  await signInAsNew(page);
  const rust = await addSkill(page, "Rust", "Beginner");
  const detected = [{ ...newSkill("Rust"), level: "Expert", years: 8, profile_skill: rust }];
  await onGitHub(page, { detected });
  await page.goto("profile");
  await importFromGitHub(page);
  await expect(page.getByText("already in profile", { exact: true })).toBeVisible();
  await expect(page.getByRole("radio", { name: "Keep mine" })).toBeChecked();
  await expect(page.getByText("Beginner, 2 years")).toBeVisible();
  await expectGoodPage(page);

  await page.getByRole("button", { name: "Add the selected skills" }).first().click();
  await expect(page.getByRole("alert")).toContainText("Select at least one skill that is not in");

  await page.getByRole("radio", { name: "Use suggested" }).check();
  await page.getByRole("button", { name: "Add the 1 selected skill" }).first().click();
  await expect(status(page, "1 skill updated with the suggested values.")).toBeVisible();
  await expect(page.getByLabel("Level of Rust")).toHaveValue("Expert");
  await expect(skillRow(page, "Rust")).toContainText("manual"); // who added it first
});

test("the suggested rating is chosen with the arrow keys, for its own skill only", async ({
  page,
}) => {
  await signInAsNew(page);
  const mine = [await addSkill(page, "Rust"), await addSkill(page, "Zig")];
  await onGitHub(page, {
    detected: ["Rust", "Zig"].map((name, index) => ({
      ...newSkill(name),
      level: "Expert",
      profile_skill: mine[index],
    })),
  });
  await page.goto("profile");
  await importFromGitHub(page);
  const rust = page.getByRole("group", { name: "Rust: keep your rating" });
  const [keep, use] = [rust.getByLabel("Keep mine"), rust.getByLabel("Use suggested")];

  await tabTo(page, keep);
  await page.keyboard.press("ArrowDown");
  await expect(use).toBeChecked();
  await expect(use).toBeFocused();
  await page.keyboard.press("ArrowUp");
  await expect(keep).toBeChecked();
  await page.keyboard.press("ArrowRight");
  await expect(use).toBeChecked();
  await tabTo(page, page.getByRole("button", { name: "Add the 1 selected skill" }).last());
  await page.keyboard.press("Enter");

  await expect(status(page, "1 skill updated with the suggested values.")).toBeFocused();
  await expect(page.getByLabel("Level of Rust")).toHaveValue("Expert");
  await expect(page.getByLabel("Level of Zig")).toHaveValue("Intermediate");
});

test("only the skills that are taken must have valid years", async ({ page }) => {
  await signInAsNew(page);
  await onGitHub(page, { detected: [newSkill("Rust"), newSkill("Zig")] });
  await page.goto("profile");
  await importFromGitHub(page);
  const zig = page.getByRole("checkbox", { name: "Zig" });
  const add = (count: string) => page.getByRole("button", { name: `Add the ${count}` }).first();
  await page.getByLabel("Years of Zig").fill("");

  await add("2 selected skills").click();
  await expect(page.getByLabel("Years of Zig")).toBeFocused(); // the browser says what is missing
  await zig.uncheck();
  await add("1 selected skill").click();

  await expect(status(page, "1 skill added to your profile.")).toBeVisible();
  await expect(skillRow(page, "Rust")).toHaveCount(1);
});

test("another import waits until the chosen skills are added", async ({ page }) => {
  await signInAsNew(page);
  await onGitHub(page, { detected: [newSkill("Rust")] });
  let addThem = () => {};
  const mayAdd = new Promise<void>((resolve) => {
    addThem = resolve;
  });
  await page.route("**/github-import/confirmations", async (route) => {
    await mayAdd;
    await route.continue();
  });
  await page.goto("profile");
  await importFromGitHub(page);
  const changes = changesFrom(page);

  await page.getByRole("button", { name: "Add the 1 selected skill" }).first().click();
  await expect(status(page, "Adding your skills…").first()).toBeVisible();
  // `dispatchEvent`: a click that waits for the button to be enabled would wait for the answer.
  await page.getByRole("button", { name: "Import" }).dispatchEvent("click");
  addThem();

  await expect(status(page, "1 skill added to your profile.")).toBeVisible();
  expect(changes).toEqual(["POST /profile/github-import/confirmations"]);
});

test("a failed import says why, once, and skills can still be added by hand", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");

  await importFromGitHub(page); // GitHub can't be reached in these tests

  await expect(page.getByRole("alert")).toHaveText(
    "GitHub could not be reached or gave an unexpected answer. You can still add your skills by hand.",
  );
  await expect(page.getByText("No skills could be detected")).toBeHidden();
  await expect(page.getByLabel("GitHub username")).toHaveValue("dev-example");
  await expectGoodPage(page);
});

test("an incomplete import shows its reasons once, above the skills it found", async ({ page }) => {
  await signInAsNew(page);
  const message =
    "3 of 12 repositories could not be read, so some skills may be missing: GitHub is limiting" +
    " requests from this server (2); GitHub took too long to answer (1).";
  await onGitHub(page, {
    detected: [newSkill("Rust")],
    failure: { causes: ["rate limit", "timeout"], message },
  });
  await page.goto("profile");

  await importFromGitHub(page);

  await expect(page.getByText(message)).toHaveCount(1);
  await expect(page.getByText("took too long")).toHaveCount(1);
  await expect(page.getByRole("checkbox", { name: "Rust" })).toBeChecked();
  await expectGoodPage(page);
});

test("too many imports in an hour says when to try again", async ({ page }) => {
  await signInAsNew(page);
  const detail =
    "You can import from GitHub 5 times an hour. Try again in 12 minutes, or add your skills by hand.";
  await page.route("**/api/v1/profile/github-import", (route) =>
    route.fulfill({ status: 429, json: { type: "about:blank", title: "", status: 429, detail } }),
  );
  await page.goto("profile");

  await importFromGitHub(page);

  await expect(page.getByRole("alert")).toHaveText(detail);
});

test("repositories without a known skill say so", async ({ page }) => {
  await signInAsNew(page);
  await onGitHub(page, {});
  await page.goto("profile");

  await importFromGitHub(page);

  await expect(status(page, "No skills could be detected")).toBeVisible();
});

// --- 3.5 Skill map --------------------------------------------------------------------------

test("the skill map shows where the developer stands, and leads to the steps by keyboard", async ({
  page,
}) => {
  await signInAsNew(page);
  await send(page, "POST", "/profile/skills", { skill_id: 75, level: "Advanced", years: 4 });
  await send(page, "POST", "/profile/skills", { skill_id: 92, level: "Beginner", years: 1 });
  await addSkill(page, "Zig");
  const { id } = await makeRoadmap(page, "python-backend");
  await send(page, "GET", `/roadmaps/${id}/path`); // the first look at the path plans it
  await page.goto("skill-map");

  await expect(page.getByText("against your active roadmap, Python backend.")).toBeVisible();
  await expect(page.getByText(/^2 known · \d+ to learn · 0 done$/)).toBeVisible();
  await expect(page.getByRole("list", { name: "Legend" }).getByRole("listitem")).toHaveText([
    "Known",
    "To learn",
    "Done",
    "Not needed",
  ]);
  await expect(page.getByRole("region", { name: "Python" })).toContainText("PythonAdvanced");
  const sql = page.getByRole("region", { name: "SQL" });
  await expect(sql).toContainText("Beginner → Intermediate");
  await expect(page.getByRole("region", { name: "Outside the graph" })).toContainText("Zig");
  await expectGoodPage(page);

  const rest = page.getByText(/^Rest of the graph \(\d+ trees, nothing known or needed\)$/);
  await tabTo(page, rest);
  await page.keyboard.press("Enter");
  await expect(page.locator("details")).toHaveAttribute("open");
  await expectGoodPage(page);

  const step = sql.getByRole("link", { name: /^Step \d+$/ }).first();
  const number = (await step.textContent())?.replace("Step ", "");
  await step.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(new RegExp(`/app/roadmaps/${id}#step-${number}$`));
});

test("an empty skill map leads to the skill profile", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("skill-map");

  await expect(page.getByText("Your map is empty for now.")).toBeVisible();
  await expectGoodPage(page);
  await page.getByRole("link", { name: "Add your skills" }).click();

  await expect(page).toHaveURL(/\/app\/profile$/);
});

// --- Goals ----------------------------------------------------------------------------------

const AI_OFF = "AI is unavailable right now — showing a standard result.";
const ownGoal = (page: Page) => page.getByLabel("Or describe your own goal");
const questions = (page: Page) =>
  page.getByRole("heading", { name: "A few questions about your goal" });
const build = (page: Page) => page.getByRole("button", { name: "Build my roadmap" });
const isOnRoadmap = (page: Page) => expect(page).toHaveURL(/\/app\/roadmaps\/\d+$/);

test("a goal template asks the fixed questions and makes the roadmap, by keyboard", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto("profile");

  await tabTo(page, page.getByRole("button", { name: "Python backend" }));
  await page.keyboard.press("Enter");
  await expect(questions(page)).toBeVisible();
  await expectGoodPage(page);
  await tabTo(page, page.getByLabel("Hours per week"));
  await page.keyboard.press("ControlOrMeta+a");
  await page.keyboard.type("7");
  await page.getByLabel("Target domain (optional)").fill("fintech");
  await tabTo(page, build(page));
  await page.keyboard.press("Enter");

  await isOnRoadmap(page);
  const id = Number(page.url().split("/").at(-1));
  expect(await send(page, "GET", `/roadmaps/${id}`)).toMatchObject({
    template_id: "python-backend",
    hours_per_week: 7,
    target_domain: "fintech",
    is_active: true,
  });
});

test("with AI off, the closest template is used and the notice shows", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await expect(page.getByLabel("It is a")).toBeHidden();
  await ownGoal(page).fill("Build a RAG chatbot for my team's docs");
  await page.getByLabel("It is a").selectOption("project");
  await page.getByRole("button", { name: "Find the skills for this project" }).click();

  await expect(questions(page)).toBeVisible();
  await expect(status(page, AI_OFF)).toContainText("Reason: AI switched off.");
  await expect(page.getByLabel("Target domain (optional)")).toBeHidden(); // for a job only
  await build(page).click();

  await isOnRoadmap(page);
  await expect(status(page, AI_OFF)).toContainText("Reason: AI switched off.");
  await expect(page.getByText(AI_OFF)).toHaveCount(1);
  const id = Number(page.url().split("/").at(-1));
  expect(await send(page, "GET", `/roadmaps/${id}`)).toMatchObject({
    goal: "Build a RAG chatbot for my team's docs",
    goal_source: "fallback",
    template_id: "ai-engineer",
  });
});

test("with AI off and no template close enough, one is asked for, and the page says why", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.goto("profile");
  await ownGoal(page).fill("Write poems about gardens");
  await page.getByRole("button", { name: "Find the skills for this role" }).click();
  await build(page).click();

  await expect(page.getByRole("alert")).toHaveText(
    "We could not turn your goal into skills: pick one of the goal templates. AI is unavailable: AI switched off.",
  );
  await expect(ownGoal(page)).toHaveValue("Write poems about gardens");
  await expectGoodPage(page);

  await page.getByRole("button", { name: "Python backend" }).click();
  await build(page).click();
  await isOnRoadmap(page);
});

test("an empty goal and a refused answer say why, and keep what was typed", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await page.getByRole("button", { name: "Find the skills for this role" }).click();
  await expect(page.getByRole("alert")).toHaveText("Describe your goal in 1 to 300 characters.");
  await expect(ownGoal(page)).toHaveAttribute("aria-invalid", "true");

  await page.getByRole("button", { name: "Python backend" }).click();
  await page.getByLabel("Target date (optional)").fill("2020-01-01");
  await page.getByLabel("Target domain (optional)").fill("media");
  await build(page).click();

  await expect(page.getByRole("alert")).toHaveText("The target date must be a date in the future.");
  await expect(page.getByLabel("Target date (optional)")).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("Target domain (optional)")).toHaveValue("media");
  await expectGoodPage(page);
});

test("the AI's questions are asked and their answers sent; one may be skipped", async ({
  page,
}) => {
  await signInAsNew(page);
  await page.route("**/api/v1/goal-questions", (route) =>
    route.fulfill({
      json: {
        questions: [
          { text: "Which kind of service?", kind: "short text", options: [] },
          { text: "How big?", kind: "single choice", options: ["Small", "Large"] },
        ],
        asks_purpose: true,
        existing_roadmap_id: null,
        ai_unavailable: null,
        model_switch: null,
      },
    }),
  );
  await page.goto("profile");
  await ownGoal(page).fill("Learn Python web services");
  await page.getByLabel("It is a").selectOption("new stack");
  await page.getByRole("button", { name: "Find the skills for this stack" }).click();

  await page.getByLabel("Which kind of service?").fill("Payments");
  await expect(page.getByLabel("How big?")).toHaveValue(""); // "Skip this question"
  await expect(page.getByLabel("Target domain (optional)")).toBeVisible();
  await page.getByRole("radio", { name: "To build something" }).check();
  await expect(page.getByLabel("Target domain (optional)")).toBeHidden();
  await expectGoodPage(page);
  await page.getByRole("button", { name: "Change the goal" }).click();
  await expect(ownGoal(page)).toHaveValue("Learn Python web services");
  await page.getByRole("button", { name: "Find the skills for this stack" }).click();
  await expect(page.getByLabel("Which kind of service?")).toHaveValue("Payments");
  await build(page).click();

  await isOnRoadmap(page);
  const id = Number(page.url().split("/").at(-1));
  expect(await send(page, "GET", `/roadmaps/${id}`)).toMatchObject({
    purpose: "build",
    follow_ups: [{ question: "Which kind of service?", answer: "Payments" }],
  });
});

test("the roadmaps are listed, switched, and a ready-made goal reopens its own", async ({
  page,
}) => {
  await signInAsNew(page);
  await addSkill(page, "Zig");
  const python = await makeRoadmap(page, "python-backend");
  const data = await makeRoadmap(page, "data-engineer");
  await page.goto("profile");
  await expect(page.getByRole("heading", { name: "Active roadmap" })).toBeVisible();
  const listed = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "My roadmaps" }) })
    .getByRole("listitem");
  await expect(listed).toHaveCount(2);
  await expect(listed.filter({ hasText: "Active" })).toContainText("Data engineer");
  await expectGoodPage(page);

  await page.getByRole("button", { name: "Switch to this roadmap: Python backend" }).click();
  await expect(page).toHaveURL(new RegExp(`/app/roadmaps/${python.id}$`));
  await expect(page.getByRole("link", { name: "My roadmap · Python backend" })).toBeVisible();

  await page.goto("profile");
  await page.getByRole("link", { name: "New goal" }).click();
  await expect(page.getByText("A new goal gets its own roadmap")).toBeVisible();
  await expectGoodPage(page);
  await page.getByRole("button", { name: "Data engineer" }).click();
  await expect(page).toHaveURL(new RegExp(`/app/roadmaps/${data.id}$`));
});

// --- One request at a time ------------------------------------------------------------------

/** Two clicks with nothing between them, not even a render: `second` may be another button. */
async function clickTwice(first: Locator, second = first): Promise<void> {
  const other = await second.elementHandle();
  await first.evaluate((button: HTMLElement, other) => {
    button.click();
    (other as HTMLElement).click();
  }, other);
}

/** The changes that the page asks the API for from now on, such as "POST /roadmaps". Not the AI's
 * text, which the roadmap page asks for by itself once it is open. */
function changesFrom(page: Page): string[] {
  const changes: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "GET" || request.url().endsWith("/path/enrichment")) return;
    changes.push(`${request.method()} ${request.url().split("/api/v1")[1]}`);
  });
  return changes;
}

test("two clicks at once ask about a goal once, and make one roadmap", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  const changes = changesFrom(page);
  await ownGoal(page).fill("Build a RAG chatbot for my team's docs");

  await clickTwice(page.getByRole("button", { name: "Find the skills for this role" }));
  await expect(questions(page)).toBeVisible();
  await clickTwice(build(page));
  await isOnRoadmap(page);

  expect(changes).toEqual(["POST /goal-questions", "POST /roadmaps/free-text"]);
  expect(await send(page, "GET", "/roadmaps")).toHaveLength(1);
});

test("two goal templates clicked at once ask about the first only", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  const changes = changesFrom(page);

  await clickTwice(
    page.getByRole("button", { name: "Python backend" }),
    page.getByRole("button", { name: "Data engineer" }),
  );
  await expect(questions(page)).toBeVisible();

  await expect(page.getByRole("main")).toContainText("Python backend");
  expect(changes).toEqual(["POST /goal-questions"]);
});

test("two clicks at once change the skills, the roadmap and the developer once", async ({
  page,
}) => {
  await signInAsNew(page);
  const { id: skill } = await send<{ id: number }>(page, "POST", "/profile/custom-skills", {
    name: "Rust",
    level: "Beginner",
    years: 1,
  });
  const { id } = await makeRoadmap(page, "python-backend");
  await makeRoadmap(page, "data-engineer");
  await makeRoadmap(page, "ai-engineer");
  await page.goto("profile");
  const changes = changesFrom(page);

  await clickTwice(page.getByRole("button", { name: "Save Rust" }));
  await expect(status(page, "Rust saved.")).toBeVisible();
  await clickTwice(page.getByRole("button", { name: "Remove Rust" }));
  await expect(status(page, "Rust removed.")).toBeVisible();
  await clickTwice(
    page.getByRole("button", { name: "Switch to this roadmap: Python backend" }),
    page.getByRole("button", { name: "Switch to this roadmap: Data engineer" }),
  );
  await expect(page).toHaveURL(new RegExp(`/app/roadmaps/${id}$`));
  await clickTwice(page.getByRole("button", { name: "Switch developer" }));
  await expect(page.getByRole("heading", { name: "Choose your profile" })).toBeVisible();

  expect(changes).toEqual([
    `PUT /profile/skills/${skill}`,
    `DELETE /profile/skills/${skill}`,
    `POST /roadmaps/${id}/activation`,
    "DELETE /session/developer",
  ]);
});

test("after a failure the same button sends again", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await page.getByRole("button", { name: "Python backend" }).click();
  let down = true;
  await page.route("**/api/v1/roadmaps", (route) =>
    down && route.request().method() === "POST" ? route.abort() : route.continue(),
  );
  const changes = changesFrom(page);

  await clickTwice(build(page));
  await expect(page.getByRole("alert")).toContainText("Waystack does not answer.");
  expect(changes).toEqual(["POST /roadmaps"]);
  down = false;
  await clickTwice(build(page));

  await isOnRoadmap(page);
  expect(changes).toEqual(["POST /roadmaps", "POST /roadmaps"]);
});

// --- Unsaved answers ------------------------------------------------------------------------

const question = (page: Page) => page.getByRole("dialog", { name: "Leave without saving?" });
const stay = (page: Page) => page.getByRole("button", { name: "Stay on this page" });
const leave = (page: Page) => page.getByRole("button", { name: "Leave", exact: true });

/** A developer who came to their profile from the skill map, and typed a goal. */
async function typeAGoal(page: Page): Promise<void> {
  await signInAsNew(page, "Maya Example");
  await page.goto("skill-map");
  await page.getByRole("link", { name: "Skill profile" }).click();
  await ownGoal(page).fill("Learn Rust");
}

test("a link and Back ask before a typed goal is lost", async ({ page }) => {
  await typeAGoal(page);

  await page.getByRole("link", { name: "Your account" }).focus();
  await page.keyboard.press("Enter");
  await expect(question(page)).toBeVisible();
  await expect(stay(page)).toBeFocused();
  await expectGoodPage(page);
  await page.keyboard.press("Escape");
  await expect(question(page)).toBeHidden();
  await expect(page.getByRole("link", { name: "Your account" })).toBeFocused();
  await expect(ownGoal(page)).toHaveValue("Learn Rust");

  await page.goBack();
  await expect(question(page)).toBeVisible();
  await stay(page).click();
  await expect(page).toHaveURL(/\/app\/profile$/);
  await expect(ownGoal(page)).toHaveValue("Learn Rust");

  await page.goBack();
  await leave(page).click();
  await expect(page).toHaveURL(/\/app\/skill-map$/);
  await expect(page.getByRole("heading", { name: "Skill map" })).toBeVisible();
  await expect(question(page)).toBeHidden();
  await expect(page.getByRole("main")).toBeFocused();
});

test("answers to the questions are asked about too", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await page.getByRole("button", { name: "Python backend" }).click();
  await expect(questions(page)).toBeVisible();
  await page.getByLabel("Hours per week").fill("4");

  await page.getByRole("link", { name: "Waystack" }).click();
  await expect(question(page)).toBeVisible();
  await stay(page).click();

  await expect(page.getByLabel("Hours per week")).toHaveValue("4");
});

test("switching developer asks first, and then leaves nothing behind", async ({ page }) => {
  await typeAGoal(page);
  const switchDeveloper = page.getByRole("button", { name: "Switch developer" });

  await switchDeveloper.click();
  await stay(page).click();
  await expect(ownGoal(page)).toHaveValue("Learn Rust");
  await expect(page.getByRole("link", { name: "Your account: Maya Example" })).toBeVisible();

  // The question of the website, and not the browser's too when the site is loaded again.
  page.on("dialog", (dialog) => {
    throw new Error(`the browser asked too: ${dialog.type()}`);
  });
  await switchDeveloper.click();
  await leave(page).click();
  await expect(page.getByRole("heading", { name: "Choose your profile" })).toBeVisible();
});

test("closing the tab asks while a goal is typed, and not once it is saved", async ({ page }) => {
  await typeAGoal(page);
  const asked: string[] = [];
  page.on("dialog", async (dialog) => {
    asked.push(dialog.type());
    await dialog.dismiss();
  });

  await page.close({ runBeforeUnload: true });
  await expect.poll(() => asked).toEqual(["beforeunload"]);
  await expect(ownGoal(page)).toHaveValue("Learn Rust");

  await page.getByRole("button", { name: "Python backend" }).click();
  await build(page).click();
  await isOnRoadmap(page);
  await expect(question(page)).toBeHidden();
  await page.reload();
  expect(asked).toEqual(["beforeunload"]);
});

test("leaving without typing never asks", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("profile");
  await page.getByRole("button", { name: "Python backend" }).click();
  await expect(questions(page)).toBeVisible();

  await page.getByRole("link", { name: "Your account" }).click();

  await expect(page).toHaveURL(/\/app\/account$/);
  await expect(question(page)).toBeHidden();
});

test("a save that failed still asks before the answers are lost", async ({ page }) => {
  await typeAGoal(page);
  await page.getByRole("button", { name: "Find the skills for this role" }).click();
  await page.route("**/api/v1/roadmaps/free-text", (route) => route.abort());
  await build(page).click();
  await expect(page.getByRole("alert")).toContainText("Waystack does not answer.");

  await page.getByRole("link", { name: "Your account" }).click();
  await expect(question(page)).toBeVisible();
  await stay(page).click();

  await expect(questions(page)).toBeVisible();
});

for (const way of ["link", "button"] as const) {
  const [role, name] =
    way === "link"
      ? (["link", "Your account"] as const)
      : (["button", "Switch developer"] as const);

  test(`the question goes away when the answers are saved meanwhile: ${name}`, async ({ page }) => {
    await typeAGoal(page);
    await page.getByRole("button", { name: "Python backend" }).click();
    await page.getByLabel("Hours per week").fill("4");
    let save = () => {};
    const maySave = new Promise<void>((resolve) => {
      save = resolve;
    });
    await page.route("**/api/v1/roadmaps", async (route) => {
      if (route.request().method() === "POST") await maySave;
      await route.continue();
    });
    await build(page).click();
    await page.getByRole(role, { name }).click();
    await expect(question(page)).toBeVisible();

    save();

    await isOnRoadmap(page);
    await expect(question(page)).toBeHidden();
    await expect(page.getByRole("main")).toBeFocused();
  });
}
