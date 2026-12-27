import { expect, type Page, test } from "@playwright/test";
import type { PathOut } from "../src/api/generated/model";
import {
  afterNextFrames,
  changesFrom,
  clickTwice,
  expectGoodPage,
  send,
  signal,
  signInAsNew,
} from "./helpers";

const [GIT, SQL, PYTHON] = [233, 92, 75];

// A page may read something again just as its test ends.
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

/** A Python backend roadmap of someone who knows Python and SQL, and some Git: seven steps, 140
 * hours of work at 10 a week. */
async function newRoadmap(page: Page, answers: object = {}): Promise<number> {
  await signInAsNew(page);
  for (const [skill_id, level] of [
    [PYTHON, "Advanced"],
    [SQL, "Intermediate"],
    [GIT, "Beginner"],
  ]) {
    await send(page, "POST", "/profile/skills", { skill_id, level, years: 1 });
  }
  const { id } = await send<{ id: number }>(page, "POST", "/roadmaps", {
    template_id: "python-backend",
    hours_per_week: 10,
    ...answers,
  });
  return id;
}

const readPath = (page: Page, id: number) => send<PathOut>(page, "GET", `/roadmaps/${id}/path`);

const card = (page: Page, name: RegExp) => page.getByRole("region", { name });
const steps = (page: Page) => page.getByRole("list", { name: "Steps" });
const step = (page: Page, name: string) =>
  steps(page)
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { name }) });
const pathVersion = (page: Page, version: number) =>
  expect(page.getByRole("heading", { name: `Learning path · version ${version} ` })).toBeVisible();
const evidence = (page: Page, name: string) =>
  step(page, name).getByLabel("Your evidence for the checkpoint");
const aiOff = (page: Page) => page.getByText(/Reason: AI switched off/);
const retryAi = (page: Page) => page.getByRole("button", { name: "Retry AI" });

/** Keeps back the first answer from `url`. Not with the `times` option of `page.route()`: once its
 * last route is used up, Playwright lets go of what is still kept back. */
async function holdFirst(page: Page, url: string) {
  const [taken, released, answered] = [signal(), signal(), signal()];
  let first = true;
  await page.route(url, async (route) => {
    if (!first) return route.fallback();
    first = false;
    const answer = await route.fetch();
    taken.give();
    await released.given;
    await route.fulfill({ response: answer }).catch(() => {}); // the page may not wait any more
    answered.give();
  });
  return { taken: taken.given, release: released.give, answered: answered.given };
}

// --- What the page shows ------------------------------------------------------------------------

test("a roadmap shows its gap, its path and what comes next, also with the AI off", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);

  await expect(page).toHaveTitle("Python backend · Waystack");
  await expect(page.getByRole("heading", { name: "Python backend" })).toBeVisible();
  await expect(card(page, /^Gap · 7 skills to learn/).getByRole("row")).toHaveCount(8);
  await expect(card(page, /^Already covered/)).toContainText("Python");
  await expect(card(page, /^Summary/)).toContainText("Progress 0 / 7");
  await expect(card(page, /^Summary/)).toContainText("No target date");
  await pathVersion(page, 1);
  await expect(page.getByText(/^Expected finish: \d+ \w+ \d{4} \(14 weeks\)$/)).toBeVisible();

  // Only the next step is open; the others are one line that opens.
  await expect(step(page, "1. Git")).toContainText("Next step");
  await expect(evidence(page, "1. Git")).toBeVisible();
  await expect(step(page, "2. API")).toContainText("To do");
  await expect(evidence(page, "2. API")).toBeHidden();
  await step(page, "2. API").getByRole("heading").click();
  await expect(step(page, "2. API").getByText("Learning objective:")).toBeVisible();

  await expect(page.getByText("AI is unavailable right now")).toBeVisible();
  await expect(aiOff(page)).toBeVisible();
  await expect(retryAi(page)).toBeVisible();
  await expectGoodPage(page);
});

test("a new roadmap has its steps in the list, the header and the skill map, whose links open them", async ({
  page,
}) => {
  await newRoadmap(page);
  await send(page, "PUT", "/profile/runway", { duration: "18 weeks" });

  // Nothing has read the path yet.
  await page.goto("skill-map");
  await expect(page.getByRole("link", { name: "Step 6", exact: true })).toBeVisible();
  await expect(page.getByRole("banner")).toContainText("behind");
  await page.goto("profile");
  await expect(page.getByRole("main")).toContainText("0 / 7 steps done");

  await page.getByRole("link", { name: "Skill map" }).click();
  await page.getByRole("link", { name: "Step 7", exact: true }).focus();
  await page.keyboard.press("Enter");

  await expect(steps(page).getByRole("heading")).toHaveCount(7);
  await expect(evidence(page, "7. ")).toBeVisible();
  await expect(step(page, "7. ").locator("summary")).toBeFocused();
  await expect(step(page, "7. ")).toBeInViewport();
});

test("after a change on the roadmap page the skill map is current", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await page.getByRole("button", { name: "Exclude Docker" }).click();
  await pathVersion(page, 2);

  await page.getByRole("link", { name: "Skill map" }).click();

  await expect(page.getByRole("link", { name: "Step 6", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Step 7", exact: true })).toHaveCount(0);
});

test("a goal in the developer's own words shows the skills it was matched to", async ({ page }) => {
  await signInAsNew(page);
  const { id } = await send<{ id: number }>(page, "POST", "/roadmaps/free-text", {
    goal: "Build a python api",
    follow_ups: [{ question: "For whom?", answer: "A clinic" }],
  });

  await page.goto(`roadmaps/${id}`);

  await expect(page.getByText("Matched to the goal template Python backend.")).toBeVisible();
  await expect(page.getByRole("list", { name: /Target skills/ })).toContainText(
    "Git · Intermediate",
  );
  await expect(page.getByText("A clinic")).toBeVisible();
  await expect(aiOff(page)).toBeVisible();
  await expectGoodPage(page);
});

test("the target domain is saved, and cleared by a blank one", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  const field = page.getByLabel("Target domain");

  await field.fill("FinTech");
  await field.press("Enter");
  await expect(field).toHaveValue("fintech"); // as Waystack stores it
  await expect(page.getByRole("button", { name: "Save" })).toBeEnabled();
  await expect(field).toBeFocused();
  // Known ones are suggested.
  const list = await field.getAttribute("list");
  await expect(page.locator(`[id="${list}"] option[value="healthtech"]`)).toHaveCount(1);

  await field.fill("");
  await field.press("Enter");
  await expect
    .poll(
      async () =>
        (await send<{ target_domain: string }>(page, "GET", `/roadmaps/${id}`)).target_domain,
    )
    .toBeNull();
});

test("an address without a roadmap says so", async ({ page }) => {
  await signInAsNew(page);
  await page.goto("roadmaps/none");
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();

  await page.goto("roadmaps/999999999");
  await expect(page.getByRole("alert")).toContainText("No such roadmap.");
});

// --- The gap ------------------------------------------------------------------------------------

test("excluding, undoing and adding a skill brings the path and the header up to date, by keyboard (#208)", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  // 12 weeks to learn and 8 to find a job; the path takes 14, and 12 without Git.
  await send(page, "PUT", "/profile/runway", { duration: "20 weeks" });
  await page.goto(`roadmaps/${id}`);
  const deadline = page.getByRole("link", { name: /^Learning deadline / });
  await expect(deadline).toHaveText(/ · behind$/);

  await page.getByRole("button", { name: "Exclude Git" }).focus();
  await page.keyboard.press("Enter");

  await pathVersion(page, 2);
  await expect(deadline).toHaveText(/ · on track$/);
  await expect(step(page, "Git")).toHaveCount(0);
  await expect(card(page, /^Excluded by you/)).toContainText("Git");
  const changed = card(page, /^What changed · version 1 → 2/);
  await expect(changed).toContainText(/dropped\s*Git\s*· Intermediate · excluded by you/);
  // It shows where the click was, and the keyboard goes on from there.
  await expect(page.locator("div:focus")).toContainText("What changed");
  await expect(
    page.locator("section#adjustments + div").getByRole("heading", { name: /^What changed/ }),
  ).toBeVisible();
  await expectGoodPage(page);

  await expect(page.getByRole("button", { name: "Undo Git" })).toBeEnabled();
  await page.getByRole("button", { name: "Undo Git" }).focus();
  await page.keyboard.press("Enter");
  await pathVersion(page, 3);
  await expect(deadline).toHaveText(/ · behind$/);
  await expect(step(page, "1. Git")).toHaveCount(1);

  await page.getByRole("button", { name: "Exclude Git" }).click();
  await pathVersion(page, 4);
  await expect(deadline).toHaveText(/ · on track$/);
  await page.getByLabel("Add a skill to the gap").fill("Rust");
  await page.getByLabel("Target level").selectOption("Intermediate");
  await expect(page.getByRole("button", { name: "Add to gap" })).toBeEnabled();
  await page.getByLabel("Add a skill to the gap").press("Enter");
  await pathVersion(page, 5);
  await expect(deadline).toHaveText(/ · behind$/);
  await expect(step(page, "Rust")).toHaveCount(1);
  await expect(page.getByLabel("Add a skill to the gap")).toBeFocused();
  await expect(card(page, /^Gap/).getByRole("row", { name: /Rust/ })).toContainText("custom skill");
  await expect(page.getByLabel("Add a skill to the gap")).toHaveValue("");
});

test("a mandatory skill can't be excluded, and the page says why", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  const gap = card(page, /^Gap/);

  await expect(gap.getByRole("button", { name: "Exclude Docker" })).toBeVisible();
  await expect(gap.getByRole("row", { name: /AI-assisted coding/ })).toContainText(
    "always part of the path · capped at Beginner",
  );
  await expect(gap.getByRole("button", { name: /AI-assisted/ })).toHaveCount(0);
  await expect(gap).toContainText(
    "AI-assisted coding is always part of the path: it can't be excluded.",
  );

  const name = page.getByLabel("Add a skill to the gap");
  await name.fill("AI-assisted coding");
  await page.getByLabel("Target level").selectOption("Advanced");
  await name.press("Enter");
  await expect(card(page, /^Your adjustments/)).toContainText(
    "Added AI-assisted coding at Advanced (counts at Beginner)",
  );
  // It makes no new version, and the keyboard stays where it was.
  await expect(name).toHaveValue("");
  await expect(name).toBeFocused();
  await pathVersion(page, 1);
});

test("a refused addition says why and keeps what was typed", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  const name = page.getByLabel("Add a skill to the gap");

  await name.fill("   ");
  await page.getByRole("button", { name: "Add to gap" }).click();

  await expect(card(page, /^Your adjustments/).getByRole("alert")).toContainText(
    "Enter the name of the skill to add.",
  );
  await expect(name).toHaveAttribute("aria-invalid", "true");
  await expect(name).toHaveValue("   ");
  await expectGoodPage(page);
});

// --- A skill with several steps -------------------------------------------------------------------

/** The page has the steps that Waystack has, no more and in the same order. */
async function expectStepsOfApi(page: Page, id: number) {
  const { steps: stored, version } = await readPath(page, id);
  await pathVersion(page, version);
  await expect(steps(page).getByRole("heading")).toContainText(
    stored.map(({ position, skill }) => `${position}. ${skill.label} `),
  );
  await expect(steps(page).getByRole("heading")).toHaveCount(stored.length);
}

async function addToGap(page: Page, name: string, level: string) {
  await page.getByLabel("Add a skill to the gap").fill(name);
  await page.getByLabel("Target level").selectOption(level);
  await page.getByRole("button", { name: "Add to gap" }).click();
  await expect(page.getByLabel("Add a skill to the gap")).toHaveValue("");
}

const undo = async (page: Page, name: string) => {
  await expect(page.getByRole("button", { name: `Undo ${name}` })).toBeEnabled();
  await page.getByRole("button", { name: `Undo ${name}` }).click();
};

test("a skill that is done and added again at a higher level leaves the page with both its steps", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();
  await pathVersion(page, 2);
  await addToGap(page, "Git", "Expert");
  await pathVersion(page, 3);
  await expectStepsOfApi(page, id);
  await expect(step(page, "Git")).toHaveCount(2);

  await page.getByRole("button", { name: "Exclude Git" }).click();

  await pathVersion(page, 4);
  await expect(step(page, "Git")).toHaveCount(0);
  await expectStepsOfApi(page, id);
  // Both are in the list of changes, there and on the version's own page.
  const dropped = page.getByRole("listitem").filter({ hasText: /dropped\s*Git/ });
  await expect(dropped).toHaveCount(2);
  await page.goto(`roadmaps/${id}/versions/3`);
  await expect(
    card(page, /^Steps/)
      .getByRole("listitem")
      .filter({ hasText: "Git" }),
  ).toHaveCount(2);
  await page.getByRole("link", { name: "Version 4 →" }).click();
  await expect(dropped).toHaveCount(2);
  await expect(
    card(page, /^Steps/)
      .getByRole("listitem")
      .filter({ hasText: "Git" }),
  ).toHaveCount(0);
});

test("the two steps of a skill are opened, folded and refused each on its own", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  for (const next of ["2. API", "3. "]) {
    await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();
    await expect(step(page, next)).toContainText("Next step");
    await expect(retryAi(page)).toBeVisible();
  }
  await addToGap(page, "Git", "Expert");
  await pathVersion(page, 4);
  const [done, toDo] = [step(page, "Git").first(), step(page, "Git").last()];
  await expect(done).toContainText("Done · self-reported");
  await expect(toDo).toContainText("Next step");
  const isOpen = async (card: typeof done, open: boolean) =>
    expect(card.getByText("Learning objective:")).toBeVisible({ visible: open });

  // The skill map leads to the one to do, and opens only that.
  await page.getByRole("link", { name: "Skill map" }).click();
  const { steps: stored } = await readPath(page, id);
  const pending = stored.findLast(({ skill }) => skill.skill_id === GIT);
  await page
    .getByRole("link", { name: `Step ${pending?.position}`, exact: true })
    .first()
    .click();
  await isOpen(toDo, true);
  await expect(toDo.locator("summary")).toBeFocused();
  await isOpen(done, false);

  await done.locator("summary").press("Enter");
  await isOpen(done, true);
  await toDo.locator("summary").press("Enter");
  await isOpen(toDo, false);
  await isOpen(done, true);

  // A re-plan leaves both as they were, and adds no card.
  await addToGap(page, "Rust", "Beginner");
  await pathVersion(page, 5);
  await expectStepsOfApi(page, id);
  await isOpen(toDo, false);
  await isOpen(done, true);
  await undo(page, "Rust");
  await pathVersion(page, 6);
  await expectStepsOfApi(page, id);
  await expect(step(page, "Git")).toHaveCount(2);
  await isOpen(toDo, false);
  await isOpen(done, true);

  // A refusal is about the step that was clicked.
  await toDo.locator("summary").press("Enter");
  await expect(retryAi(page)).toBeVisible();
  await send(page, "POST", `/roadmaps/${id}/gap/additions`, { name: "Zig", level: "Beginner" });
  await readPath(page, id);
  await toDo.getByRole("button", { name: "Mark as done (self-reported)" }).click();
  await expect(toDo.getByRole("alert")).toContainText("from an earlier version");
  await expect(done.getByRole("alert")).toHaveCount(0);
  await expect(steps(page).getByRole("alert")).toHaveCount(1);

  // Done as well, it folds by itself and the other one stays open.
  await toDo.getByRole("button", { name: "Mark as done (self-reported)" }).click();
  await expect(step(page, "Git").filter({ hasText: "Done · self-reported" })).toHaveCount(2);
  await expectStepsOfApi(page, id);
  await isOpen(step(page, "Git").first(), true);
  await isOpen(step(page, "Git").last(), false);
});

// --- Links to a step ----------------------------------------------------------------------------

test("a link to a folded step opens it, and a re-plan leaves it open (#219)", async ({ page }) => {
  const id = await newRoadmap(page);

  await page.goto(`roadmaps/${id}#step-5`);

  const linked = step(page, "PostgreSQL");
  await expect(evidence(page, "PostgreSQL")).toBeVisible();
  await expect(linked.getByRole("heading")).toBeInViewport();
  await expect(linked.locator("summary")).toBeFocused();

  // Without Git, PostgreSQL is step 4: the link follows the skill, not the number.
  await page.getByRole("button", { name: "Exclude Git" }).click();
  await pathVersion(page, 2);
  await expect(linked.getByRole("heading")).toContainText("4. ");
  await expect(evidence(page, "PostgreSQL")).toBeVisible();
  await expect(evidence(page, "Docker")).toBeHidden();

  // Another step's link on the same page, where only the part after # changes.
  await page.evaluate(() => {
    window.location.hash = "#step-6";
  });
  await expect(evidence(page, "AI-assisted coding")).toBeVisible();
  await expect(step(page, "AI-assisted coding").locator("summary")).toBeFocused();

  // Folded by hand, it stays folded.
  await linked.locator("summary").press("Enter");
  await expect(evidence(page, "PostgreSQL")).toBeHidden();
  await page.getByRole("button", { name: "Undo Git" }).click();
  await pathVersion(page, 3);
  await expect(evidence(page, "PostgreSQL")).toBeHidden();
});

test("a link to a step that does not exist is forgotten, and takes the focus from nobody later", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}#step-8`);
  await pathVersion(page, 1);
  await evidence(page, "1. Git").pressSequentially("I rebased");

  await send(page, "POST", `/roadmaps/${id}/gap/additions`, { name: "Rust", level: "Beginner" });
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await pathVersion(page, 2);
  await expect(steps(page).getByRole("heading", { name: /^8\. / })).toBeVisible();
  await afterNextFrames(page);

  await expect(evidence(page, "1. Git")).toBeFocused();
  await expect(
    steps(page).getByRole("listitem").nth(7).getByLabel("Your evidence for the checkpoint"),
  ).toBeHidden();
});

test("the header's deadline and the summary's links lead to their part of the page", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await send(page, "PUT", "/profile/runway", { duration: "20 weeks" });
  await page.goto(`roadmaps/${id}`);

  await page.getByRole("link", { name: "Next step: Git" }).click();
  await expect(step(page, "1. Git").locator("summary")).toBeFocused();
  await expect(step(page, "1. Git").getByRole("heading")).toBeInViewport();

  await page.getByRole("link", { name: /^Learning deadline / }).click();
  await expect(page.locator("#learning-deadline")).toBeFocused();
  await expect(page.locator("#learning-deadline")).toBeInViewport();
});

// --- Answers and typing that cross ----------------------------------------------------------------

test("evidence being typed survives a change of the path, with the keyboard's place", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await step(page, "2. API").getByRole("heading").click();
  await evidence(page, "2. API").pressSequentially("I built a small");

  // Another tab completes the step before it: this one becomes the next step, with a new ID.
  const { next_step_id } = await readPath(page, id);
  await send(page, "POST", `/roadmaps/${id}/steps/${next_step_id}/completion`);
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await pathVersion(page, 2);
  await expect(step(page, "2. API")).toContainText("Next step");

  await expect(evidence(page, "2. API")).toBeFocused();
  await page.keyboard.type(" API with two endpoints.");
  await expect(evidence(page, "2. API")).toHaveValue("I built a small API with two endpoints.");

  await page.getByRole("button", { name: "Exclude Docker" }).click();
  await pathVersion(page, 3);
  await expect(evidence(page, "2. API")).toHaveValue("I built a small API with two endpoints.");

  // It is sent for the step as it is now.
  await step(page, "2. API").getByRole("button", { name: "Submit for review" }).click();
  await expect(step(page, "2. API").getByText("Not reviewed: AI unavailable")).toBeVisible();
  await expect(evidence(page, "2. API")).toHaveValue("");
});

test("an answer about an older path never replaces a newer one", async ({ page }) => {
  const id = await newRoadmap(page);
  // The AI's answer for version 1, and version 1 itself, read again just before the change. Both
  // are taken from Waystack now and reach the page only after version 2.
  const text = await holdFirst(page, "**/path/enrichment");
  await page.goto(`roadmaps/${id}`);
  await pathVersion(page, 1);
  await text.taken;
  const read = await holdFirst(page, "**/path");
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await read.taken;

  await page.getByRole("button", { name: "Exclude Git" }).click();
  await pathVersion(page, 2);
  read.release();
  await read.answered;
  await pathVersion(page, 2);
  text.release();
  await text.answered;

  // The page then asks for what version 2 still lacks, and shows that.
  await expect(retryAi(page)).toBeVisible();
  await pathVersion(page, 2);
  await expect(step(page, "Git")).toHaveCount(0);
});

test("typed evidence comes back with its step", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await evidence(page, "1. Git").fill("I rebased a branch and solved a conflict.");
  await step(page, "1. Git").getByLabel("Public link").fill("https://example.com/my-branch");

  await page.getByRole("button", { name: "Exclude Git" }).click();
  await pathVersion(page, 2);
  // Its step is gone, the text is not.
  const unsent = page.getByRole("region", { name: "Your unsent evidence for Git" });
  await expect(unsent).toContainText("I rebased a branch and solved a conflict.");
  await expect(unsent).toContainText("https://example.com/my-branch");
  await expectGoodPage(page);

  await expect(page.getByRole("button", { name: "Undo Git" })).toBeEnabled();
  await page.getByRole("button", { name: "Undo Git" }).click();
  await pathVersion(page, 3);
  await expect(evidence(page, "1. Git")).toHaveValue("I rebased a branch and solved a conflict.");
  await expect(step(page, "1. Git").getByLabel("Public link")).toHaveValue(
    "https://example.com/my-branch",
  );
  await expect(unsent).toHaveCount(0);

  // Only this page has it: nothing in the browser's storage, and nothing after leaving.
  expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
  await page.reload();
  await expect(evidence(page, "1. Git")).toHaveValue("");
});

for (const button of ["Submit for review", "Mark as done (self-reported)"]) {
  test(`typed evidence is let go as soon as "${button}" is answered`, async ({ page }) => {
    const id = await newRoadmap(page);
    await page.goto(`roadmaps/${id}`);
    await expect(retryAi(page)).toBeVisible();
    await evidence(page, "1. Git").fill(TYPED);
    // The page reads the deadline again after the answer, and this time that takes long.
    const [reading, late] = [signal(), signal()];
    await page.route("**/steps/**", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      const answer = await route.fetch();
      await page.route("**/deadline", async (read) => {
        reading.give();
        await late.given;
        await read.fallback().catch(() => {}); // the page may not wait any more
      });
      await route.fulfill({ response: answer });
    });

    await page.getByRole("button", { name: button }).click();
    await reading.given;

    if (button === "Submit for review") {
      await expect(step(page, "1. Git").getByText("Not reviewed: AI unavailable")).toBeVisible();
      await expect(evidence(page, "1. Git")).toHaveValue("");
    } else {
      await expect(step(page, "1. Git")).toContainText("Done · self-reported");
    }
    await expect(page.getByRole("region", { name: /^Your unsent evidence/ })).toHaveCount(0);
    await page.getByRole("link", { name: "Skill map" }).click();
    await expect(page).toHaveURL(/\/skill-map$/);
    await expect(question(page)).toBeHidden();
    late.give();
  });
}

test("evidence refused because another tab dropped its step stays readable", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  await evidence(page, "1. Git").fill("I rebased a branch and solved a conflict.");
  await send(page, "POST", `/roadmaps/${id}/gap/exclusions`, { skill_id: GIT });
  await readPath(page, id);

  await page.getByRole("button", { name: "Submit for review" }).click();

  await pathVersion(page, 2);
  await expect(page.getByRole("alert")).toContainText("That step is from an earlier version");
  // The button is gone, so the keyboard goes on from the reason.
  await expect(page.getByRole("alert")).toBeFocused();
  await expect(page.getByRole("region", { name: "Your unsent evidence for Git" })).toContainText(
    "I rebased a branch and solved a conflict.",
  );
  await expectGoodPage(page);
});

test("a step that another tab replaced is not marked done, and the page keeps saying so", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  await send(page, "POST", `/roadmaps/${id}/gap/additions`, { name: "Rust", level: "Beginner" });
  await readPath(page, id);
  const text = await holdFirst(page, "**/path/enrichment");

  await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();

  const refusal = step(page, "1. Git").getByRole("alert");
  await expect(refusal).toHaveText(
    "That step is from an earlier version of your path, so it was not marked done. This is the current version.",
  );
  await pathVersion(page, 2);
  await expect(card(page, /^Summary/)).toContainText("Progress 0 / 8");

  // The AI's answer about the new version has its own notice, and takes nothing away.
  await text.taken;
  text.release();
  await expect(retryAi(page)).toBeVisible();
  await expect(aiOff(page)).toBeVisible();
  await expect(refusal).toBeVisible();

  // The next try starts afresh.
  await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();
  await expect(card(page, /^Summary/)).toContainText("Progress 1 / 8");
  await expect(refusal).toHaveCount(0);
});

// --- Leaving with typed evidence -------------------------------------------------------------------

const question = (page: Page) => page.getByRole("dialog", { name: "Leave without saving?" });
const stay = (page: Page) => page.getByRole("button", { name: "Stay on this page" });
const TYPED = "I rebased a branch and solved a conflict.";

test("leaving with typed evidence asks first: a link, Back and Switch developer", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto("profile");
  await page.getByRole("link", { name: "Python backend", exact: true }).click();
  await pathVersion(page, 1);
  await evidence(page, "1. Git").fill(TYPED);

  for (const leave of [
    () => page.getByRole("link", { name: "Skill map" }).click(),
    () => page.goBack(),
    () => page.getByRole("button", { name: "Switch developer" }).click(),
  ]) {
    await leave();
    await expect(question(page)).toBeVisible();
    await stay(page).click();
    await expect(question(page)).toBeHidden();
    await expect(page).toHaveURL(new RegExp(`/roadmaps/${id}$`));
    await expect(evidence(page, "1. Git")).toHaveValue(TYPED);
  }

  await page.getByRole("link", { name: "Skill map" }).click();
  await page.getByRole("button", { name: "Leave", exact: true }).click();
  await expect(page).toHaveURL(/\/skill-map$/);
});

test("evidence whose step is gone is asked about too, and the re-plan itself never asks", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await evidence(page, "1. Git").fill(TYPED);

  await page.getByRole("button", { name: "Exclude Git" }).click();
  await pathVersion(page, 2);
  await page.evaluate(() => {
    window.location.hash = "#step-3";
  });
  await expect(step(page, "3. ").locator("summary")).toBeFocused();
  await expect(question(page)).toBeHidden();

  await page.getByRole("link", { name: "Skill map" }).click();
  await expect(question(page)).toBeVisible();
});

test("nothing asks when no evidence is typed, or once it is sent or its step is done", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  const isLeftAtOnce = async () => {
    await page.getByRole("link", { name: "Skill map" }).click();
    await expect(page).toHaveURL(/\/skill-map$/);
    await expect(question(page)).toBeHidden();
    await page.goto(`roadmaps/${id}`);
  };
  await page.goto(`roadmaps/${id}`);
  await evidence(page, "1. Git").fill("   ");
  await isLeftAtOnce();

  await evidence(page, "1. Git").fill(TYPED);
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(evidence(page, "1. Git")).toHaveValue("");
  await isLeftAtOnce();

  await evidence(page, "1. Git").fill(TYPED);
  await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();
  await expect(step(page, "1. Git")).toContainText("Done · self-reported");
  await isLeftAtOnce();
});

// --- One request at a time ------------------------------------------------------------------------

test("two clicks at once pay for one review and one AI text, and complete one step", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  const git = (await readPath(page, id)).next_step_id;
  const changes = changesFrom(page);

  await clickTwice(retryAi(page));
  await expect.poll(() => changes).toHaveLength(1);
  await expect(retryAi(page)).toBeVisible();

  await evidence(page, "1. Git").fill(TYPED);
  await clickTwice(page.getByRole("button", { name: "Submit for review" }));
  await expect(evidence(page, "1. Git")).toHaveValue("");
  expect(changes).toEqual([
    `POST /roadmaps/${id}/path/enrichment`,
    `POST /roadmaps/${id}/steps/${git}/evidence`,
  ]);

  // Also when the two are different buttons of the form.
  const markDone = page.getByRole("button", { name: "Mark as done (self-reported)" });
  await evidence(page, "1. Git").fill(TYPED);
  await expect(markDone).toBeEnabled();
  await clickTwice(markDone, page.getByRole("button", { name: "Submit for review" }));
  await expect(step(page, "1. Git")).toContainText("Done · self-reported");
  await expect(retryAi(page)).toBeVisible();
  expect(changes.slice(2)).toEqual([
    `POST /roadmaps/${id}/steps/${git}/completion`,
    `POST /roadmaps/${id}/path/enrichment`, // the new version's own
  ]);
});

test("two clicks at once change the gap and the runway once", async ({ page }) => {
  const id = await newRoadmap(page);
  await send(page, "PUT", "/profile/runway", { duration: "20 weeks" });
  await page.route("**/deadline", async (route) => {
    const answer = await route.fetch();
    const deadline = await answer.json();
    Object.assign(deadline.runway, { stale: true });
    await route.fulfill({ json: deadline });
  });
  await page.goto(`roadmaps/${id}`);
  const changes = changesFrom(page, /\/(path\/enrichment|market)$/);

  await clickTwice(
    page.getByRole("button", { name: "Exclude Git" }),
    page.getByRole("button", { name: "Exclude Docker" }),
  );
  await pathVersion(page, 2);
  await expect(page.getByRole("button", { name: "Undo Git" })).toBeEnabled();
  await clickTwice(
    page.getByRole("button", { name: "Undo Git" }),
    page.getByRole("button", { name: "Exclude Docker" }),
  );
  await pathVersion(page, 3);
  const confirm = page.getByRole("button", { name: "Yes, 20 weeks from today" });
  await clickTwice(confirm);
  await expect.poll(() => changes).toHaveLength(3);
  await expect(confirm).toBeEnabled();

  expect(changes.map((change) => change.replace(/\d+/g, "N"))).toEqual([
    "POST /roadmaps/N/gap/exclusions",
    "DELETE /roadmaps/N/gap/adjustments/N",
    "POST /profile/runway/confirmation",
  ]);
});

// --- Progress -----------------------------------------------------------------------------------

test("when the AI review fails, the developer sees the notice and marks the step done, by keyboard", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  const git = step(page, "1. Git");

  await evidence(page, "1. Git").focus();
  await page.keyboard.type("I rebased a branch and solved a conflict.");
  await page.keyboard.press("Tab");
  await page.keyboard.type("https://example.com/my-branch");
  await page.keyboard.press("Tab");
  await page.keyboard.type("It explained the conflict.");
  await page.keyboard.press("Tab");
  await expect(git.getByRole("button", { name: "Submit for review" })).toBeFocused();
  await page.keyboard.press("Enter");

  await expect(git.getByText("Not reviewed: AI unavailable")).toBeVisible();
  await expect(git.getByText("I rebased a branch and solved a conflict.")).toBeVisible();
  await expect(git.getByText("AI use: It explained the conflict.")).toBeVisible();
  await expect(evidence(page, "1. Git")).toHaveValue("");
  await expect(page.getByText("AI is unavailable right now")).toBeVisible();
  await expect(aiOff(page)).toBeVisible();
  await expect(card(page, /^Summary/)).toContainText("Progress 0 / 7");
  await expectGoodPage(page);

  await page.keyboard.press("Tab");
  await expect(git.getByRole("button", { name: /^Mark as done/ })).toBeFocused();
  await expect(git.getByRole("button", { name: /^Mark as done/ })).toBeEnabled();
  await page.keyboard.press("Enter");

  await expect(git).toContainText("Done · self-reported");
  await expect(evidence(page, "1. Git")).toBeHidden();
  await expect(step(page, "2. API")).toContainText("Next step");
  await expect(evidence(page, "2. API")).toBeVisible();
  await expect(card(page, /^Summary/)).toContainText("Progress 1 / 7");
  await expect(page.getByRole("progressbar", { name: "Steps done" })).toHaveAttribute(
    "aria-valuenow",
    "1",
  );
  await expect(card(page, /^What changed/)).toContainText("Next step: API");
  await git.getByRole("heading").click();
  await expect(git.getByText("Not reviewed: AI unavailable")).toBeVisible();
  await expectGoodPage(page);
});

test("a review that says not yet shows its hint and leaves the step to do", async ({ page }) => {
  const id = await newRoadmap(page);
  const text = "I read about it and it seems fine.";
  let sent: unknown;
  await page.route("**/steps/*/evidence", async (route) => {
    const review = { verdict: "not_yet", hint: "Show the merge you made.", link_read: false };
    if (route.request().method() === "POST") {
      sent = route.request().postDataJSON();
      const path = await readPath(page, id);
      const json = {
        ...review,
        ai_unavailable: { reason: "budget used up" },
        model_switch: null,
        path,
      };
      return route.fulfill({ json });
    }
    const link = "https://example.com/x";
    const attempt = { id: 1, text, link, ai_use: null, submitted_at: "2026-12-07T09:05:00Z" };
    return route.fulfill({ json: sent ? [{ ...attempt, ...review }] : [] });
  });
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();

  await evidence(page, "1. Git").fill(text);
  await step(page, "1. Git").getByLabel("Public link").fill("https://example.com/x");
  await page.getByRole("button", { name: "Submit for review" }).click();

  const git = step(page, "1. Git");
  await expect(git).toContainText("Attempt 1 · 07 Dec 2026 09:05 UTC");
  await expect(git).toContainText("Reviewed: not yet");
  await expect(git).toContainText("Hint: Show the merge you made.");
  await expect(git).toContainText("Your link could not be read; the review used your text only.");
  await expect(page.getByText("The AI review is incomplete.")).toBeVisible();
  await expect(git).toContainText("Next step");
  expect(sent).toEqual({ text, link: "https://example.com/x", ai_use: "" });
});

test("refused evidence says why and stays in the form", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.goto(`roadmaps/${id}`);

  await evidence(page, "1. Git").fill(" ".repeat(30));
  await page.getByRole("button", { name: "Submit for review" }).click();

  await expect(step(page, "1. Git").getByRole("alert")).toHaveText(
    "Write 20 to 10,000 characters about your checkpoint.",
  );
  await expect(evidence(page, "1. Git")).toHaveAttribute("aria-invalid", "true");
  await expect(evidence(page, "1. Git")).toHaveValue(" ".repeat(30));
});

test("evidence sent while another review runs says so, stays in the form and can be sent again", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  const detail = "Another review of this roadmap's evidence is still running.";
  const answer = signal();
  let running = true;
  await page.route("**/steps/*/evidence", async (route) => {
    if (route.request().method() !== "POST" || !running) return route.fallback();
    await answer.given;
    return route.fulfill({
      status: 409,
      contentType: "application/problem+json",
      json: { type: "urn:waystack:problem:review-running", title: "Running", status: 409, detail },
    });
  });
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  const git = step(page, "1. Git");
  await evidence(page, "1. Git").fill(TYPED);
  await git.getByLabel("Public link").fill("https://example.com/x");
  await git.getByLabel("How did you use AI").fill("It explained a conflict.");

  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(retryAi(page)).toHaveAttribute("aria-disabled", "true"); // a review can re-plan
  answer.give();

  await expect(git.getByRole("alert")).toHaveText(detail);
  await expect(retryAi(page)).not.toHaveAttribute("aria-disabled", "true");
  await expect(evidence(page, "1. Git")).toHaveValue(TYPED);
  await expect(git.getByLabel("Public link")).toHaveValue("https://example.com/x");
  await expect(git.getByLabel("How did you use AI")).toHaveValue("It explained a conflict.");
  await expectGoodPage(page);

  const written = page.waitForResponse("**/path/enrichment");
  await retryAi(page).click();
  await written;
  await expect(evidence(page, "1. Git")).toHaveValue(TYPED);

  running = false;
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(git.getByText("Not reviewed: AI unavailable")).toBeVisible();
  await expect(git.getByRole("alert")).toHaveCount(0);
  await expect(evidence(page, "1. Git")).toHaveValue("");
});

test("the last step done completes the roadmap", async ({ page }) => {
  const id = await newRoadmap(page);
  let path = await readPath(page, id);
  while (path.steps.filter(({ status }) => status === "pending").length > 1) {
    path = await send(page, "POST", `/roadmaps/${id}/steps/${path.next_step_id}/completion`);
  }
  await page.goto(`roadmaps/${id}`);

  await page.getByRole("button", { name: "Mark as done (self-reported)" }).click();

  await expect(page.getByText("Roadmap complete: every step is done.")).toBeVisible();
  await expect(card(page, /^Summary/)).toContainText("No next step: every step is done.");
  await expect(card(page, /^Gap/)).toContainText("Nothing to learn");
  await expectGoodPage(page);
});

// --- The deadline ---------------------------------------------------------------------------------

test("the learning deadline marks the late steps, and a smaller buffer moves it", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  await send(page, "PUT", "/profile/runway", { duration: "18 weeks" });
  await page.goto(`roadmaps/${id}`);
  const path = card(page, /^Learning path/);

  await expect(path).toContainText("your runway's end minus the job-search buffer.");
  await expect(path).toContainText("8 weeks is our guess");
  await expect(path).toContainText("This path does not fit before your learning deadline.");
  await expect(path).toContainText("14 hours a week would fit.");
  await expect(steps(page)).toContainText("Steps below end after it.");
  await expect(step(page, "4. ")).not.toContainText("after the deadline");
  await expect(step(page, "PostgreSQL")).toContainText("after the deadline");
  await expect(card(page, /^Summary/)).toContainText("Behind your learning deadline");
  await expectGoodPage(page);

  const buffer = page.getByLabel("Job-search buffer (weeks)");
  await buffer.fill("4");
  await buffer.press("Enter");

  await expect(card(page, /^Summary/)).toContainText("On track for your learning deadline");
  await expect(page.getByRole("link", { name: /^Learning deadline / })).toHaveText(/ · on track$/);
  await expect(path).not.toContainText("does not fit");
  await expect(path).not.toContainText("is our guess");
  await expect(buffer).toHaveValue("4");
  await expect(buffer).toBeFocused();
  await expect(steps(page)).not.toContainText("after the deadline");
});

test("an old runway asks whether it still holds", async ({ page }) => {
  const id = await newRoadmap(page);
  await send(page, "PUT", "/profile/runway", { duration: "20 weeks" });
  let confirmed = false;
  await page.route("**/roadmaps/*/deadline", async (route) => {
    const answer = await route.fetch();
    const deadline = await answer.json();
    if (!confirmed) {
      Object.assign(deadline.runway, { stale: true, passed: true, end: "2026-12-01" });
    }
    await route.fulfill({ response: answer, json: deadline });
  });
  await page.route("**/runway/confirmation", (route) => {
    confirmed = true;
    return route.continue();
  });
  await page.goto(`roadmaps/${id}`);
  await expect(page.getByText("Your runway ended on 1 Dec 2026")).toBeVisible();
  await expect(page.getByText("Is your runway still 20 weeks?")).toBeVisible();
  await expectGoodPage(page);

  await page.getByRole("button", { name: "Yes, 20 weeks from today" }).click();

  await expect(page.getByText("Is your runway still")).toBeHidden();
});

// --- The AI's text, which is paid for ---------------------------------------------------------------

/** An AI that writes the steps when `write` is called. Counts what the page asks for. The market is
 * not checked: its search fails here, which is another notice (`market.spec.ts`). */
async function fakeAi(page: Page, id: number, { open = true } = {}) {
  const { given, give } = signal();
  const ai = { asked: 0, state: open ? "open" : "running", write: give };
  const show = async () => {
    const path = await readPath(page, id);
    const steps = ai.state === "done" ? path.steps.map(written) : path.steps;
    return { ...path, steps, ai_unavailable: null, enrichment: ai.state, model_switch: null };
  };
  const written = (step: PathOut["steps"][number]) => ({
    ...step,
    text_source: "ai",
    objective: `AI objective ${step.position}`,
  });
  await page.route("**/market", async (route) => {
    const market = await send<object>(page, "GET", `/roadmaps/${id}/market`);
    await route.fulfill({ json: { ...market, search_on: false } });
  });
  await page.route("**/path", async (route) => route.fulfill({ json: await show() }));
  await page.route("**/path/enrichment", async (route) => {
    ai.asked += 1;
    await given;
    ai.state = "done";
    await route.fulfill({ json: await show() });
  });
  return ai;
}

test("the AI's text is asked for once and shows when it comes", async ({ page }) => {
  const id = await newRoadmap(page);
  const ai = await fakeAi(page, id);
  await page.goto(`roadmaps/${id}`);

  await expect(page.getByText("AI is writing your steps… you can keep working.")).toBeVisible();
  const readAgain = page.waitForResponse("**/path");
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await readAgain;
  ai.write();

  await expect(step(page, "1. Git")).toContainText("Written by AI for you");
  await expect(step(page, "1. Git")).toContainText("AI objective 1");
  await expect(page.getByText("AI is writing your steps")).toBeHidden();
  await expect(page.getByText("AI is unavailable")).toBeHidden();
  expect(ai.asked).toBe(1);
});

test("a page waits while another request writes the text, and pays for nothing", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  const ai = await fakeAi(page, id, { open: false });
  await page.goto(`roadmaps/${id}`);
  await expect(page.getByText("AI is writing your steps… you can keep working.")).toBeVisible();

  ai.state = "done"; // the other tab's answer is stored

  await expect(step(page, "1. Git")).toContainText("AI objective 1");
  expect(ai.asked).toBe(0);
});

test("a page that was refused because another request writes asks again after that one", async ({
  page,
}) => {
  const id = await newRoadmap(page);
  const ai = await fakeAi(page, id);
  let refused = 0;
  await page.route("**/path/enrichment", (route) => {
    if (refused > 0) return route.fallback();
    refused += 1;
    ai.state = "running";
    return route.fulfill({
      status: 409,
      contentType: "application/problem+json",
      json: { type: "urn:waystack:problem:enrichment-running", title: "Running", status: 409 },
    });
  });
  await page.goto(`roadmaps/${id}`);
  await expect.poll(() => refused).toBe(1);
  await expect(page.getByText("AI is writing your steps… you can keep working.")).toBeVisible();

  ai.state = "open"; // that request ended without the text
  ai.write();

  await expect(step(page, "1. Git")).toContainText("AI objective 1");
  expect(ai.asked).toBe(1);
});

test("a failed AI is asked again only by the button", async ({ page }) => {
  const id = await newRoadmap(page);
  let asked = 0;
  await page.route("**/path/enrichment", (route) => {
    asked += 1;
    return route.continue();
  });
  await page.goto(`roadmaps/${id}`);
  await expect(retryAi(page)).toBeVisible();
  const readAgain = page.waitForResponse("**/path");
  await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
  await readAgain;
  await expect(retryAi(page)).toBeVisible();
  expect(asked).toBe(1);

  await retryAi(page).click();

  await expect.poll(() => asked).toBe(2);
  await expect(retryAi(page)).toBeVisible();
  await expect(aiOff(page)).toBeVisible();
});

test("an AI request without an answer says so", async ({ page }) => {
  const id = await newRoadmap(page);
  await page.route("**/path/enrichment", (route) => route.abort());
  await page.goto(`roadmaps/${id}`);

  await expect(page.getByText("The AI request got no answer.")).toBeVisible();
  await expect(retryAi(page)).toBeVisible();
});

// --- Path versions ----------------------------------------------------------------------------------

test("earlier path versions stay readable", async ({ page }) => {
  const id = await newRoadmap(page);
  const { next_step_id } = await readPath(page, id);
  await send(page, "POST", `/roadmaps/${id}/steps/${next_step_id}/completion`);
  await page.goto(`roadmaps/${id}`);
  await page.getByRole("link", { name: "History" }).click();
  await expect(card(page, /^Version history/)).toBeInViewport();

  await page.getByRole("link", { name: "version 1", exact: true }).click();

  await expect(page).toHaveTitle("Python backend · version 1 · Waystack");
  await expect(page.getByText(/^Path version 1, made .* UTC · Read-only$/)).toBeVisible();
  await expect(card(page, /^Steps/).getByRole("listitem")).toHaveText([
    /^1\. Git To do/,
    ...Array(6).fill(/To do/),
  ]);
  await expect(page.getByRole("link", { name: "← Version 0" })).toHaveCount(0);
  await expectGoodPage(page);

  await page.getByRole("link", { name: "Version 2 →" }).click();
  await expect(
    card(page, /^Steps/)
      .getByRole("listitem")
      .first(),
  ).toContainText("Done · self-reported");
  await expect(card(page, /^What changed · version 1 → 2/)).toContainText("completed");
  await expect(page.getByRole("link", { name: "Version 3 →" })).toHaveCount(0);
  await page.getByRole("link", { name: "Current path" }).click();
  await pathVersion(page, 2);
});
