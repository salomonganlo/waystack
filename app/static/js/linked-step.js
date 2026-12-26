// A link to a folded step opens it (#219), such as the skill map's /roadmaps/1#step-5. The
// browser scrolls to the step's summary line, which holds the `step-N` id, but leaves its
// <details> closed. Opened on page load, on `hashchange`, and after an htmx swap (the market
// answer redraws the path, folded). A re-plan can give the number to another step, so the
// link's step is remembered by its skill. Once folded again by hand, it is left alone.
// Without JavaScript the link still lands on the summary line.

let linkedSkill = null;

function skillOf(step) {
  return step ? (step.dataset.skillId ?? step.dataset.customSkill) : null;
}

function openLinkedStep() {
  if (linkedSkill === null) return;
  const steps = [...document.querySelectorAll("#step-list > [data-step]")];
  const folded = steps.find((step) => skillOf(step) === linkedSkill)?.querySelector("details");
  if (folded) folded.open = true; // the next step is a whole card: nothing to open
}

function followLink() {
  const target = document.getElementById(location.hash.slice(1));
  linkedSkill = skillOf(target?.closest("#step-list > [data-step]"));
  openLinkedStep();
}

// A click on a summary, by mouse or keyboard, comes before its <details> changes.
document.addEventListener("click", (event) => {
  const folding = event.target.closest?.("#step-list details[open] > summary");
  if (folding && skillOf(folding.closest("[data-step]")) === linkedSkill) linkedSkill = null;
});

window.addEventListener("hashchange", followLink);
htmx.onLoad(openLinkedStep); // after each swap
followLink();
