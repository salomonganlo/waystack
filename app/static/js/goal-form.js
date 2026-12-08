// The free-text goal button follows "It is a" (#188): its label and busy text come from the
// chosen option's data attributes. Listening on the document keeps working after htmx swaps
// the goal panel. Without JavaScript the label rendered for the chosen type stays.
document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || !select.matches("[data-goal-type]")) return;
  const option = select.selectedOptions[0];
  select.form.querySelector("[data-goal-button]").textContent = option.dataset.goalLabel;
  select.form.querySelector("#goal-busy-text").textContent = option.dataset.goalBusy;
});
