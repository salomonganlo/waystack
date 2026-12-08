// The goal forms' few behaviours. Without JavaScript every field stays visible and the
// labels the server rendered stay. Listening on the document, and `htmx.onLoad` for the
// initial state, keep them working after htmx swaps a form in.
//  - The free-text goal button follows "It is a" (#188): its label and busy text come from
//    the chosen option's data attributes.
//  - "It is a" shows once a goal is typed (#191).
//  - For a new stack, the target domain shows only "For a job" (#191); hidden, it is not sent.

function showGoalType(textarea) {
  const field = textarea.form.querySelector("[data-goal-type-field]");
  if (field) field.hidden = textarea.value.trim() === "";
}

function showTargetDomain(form) {
  const field = form.querySelector("[data-for-a-job]");
  const purpose = form.querySelector('input[name="purpose"]:checked');
  if (!field || !purpose) return;
  field.hidden = purpose.value !== "job";
  field.querySelector("input").disabled = field.hidden;
}

document.addEventListener("change", (event) => {
  const target = event.target;
  if (target instanceof HTMLInputElement && target.name === "purpose") {
    showTargetDomain(target.form);
    return;
  }
  if (!(target instanceof HTMLSelectElement) || !target.matches("[data-goal-type]")) return;
  const option = target.selectedOptions[0];
  target.form.querySelector("[data-goal-button]").textContent = option.dataset.goalLabel;
  target.form.querySelector("#goal-busy-text").textContent = option.dataset.goalBusy;
});

document.addEventListener("input", (event) => {
  if (event.target instanceof HTMLTextAreaElement && event.target.matches("[data-goal-text]")) {
    showGoalType(event.target);
  }
});

htmx.onLoad((content) => {
  content.querySelectorAll("[data-goal-text]").forEach(showGoalType);
  content.querySelectorAll("form").forEach(showTargetDomain);
});
