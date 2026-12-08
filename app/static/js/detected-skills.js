// The detected skills form (#189). Without JavaScript it posts as it is, its buttons reading
// "Add the selected skills". With it, the buttons count the ticks and "Select all / none"
// shows. Listening on the document, and `htmx.onLoad`, keep it working after an import swap.

function countTicks(form) {
  const ticks = form.querySelectorAll('input[name="selected"]:checked').length;
  const label = `Add the ${ticks} selected skill${ticks === 1 ? "" : "s"}`;
  form.querySelectorAll("[data-add-selected]").forEach((button) => {
    button.textContent = label;
  });
}

document.addEventListener("change", (event) => {
  const form = event.target.closest?.("[data-detected-form]");
  if (form && event.target.name === "selected") countTicks(form);
});

document.addEventListener("click", (event) => {
  const toggle = event.target.closest?.("[data-select-all]");
  if (!toggle) return;
  const form = toggle.closest("[data-detected-form]");
  const boxes = [...form.querySelectorAll('input[name="selected"]')];
  const tick = !boxes.every((box) => box.checked);
  boxes.forEach((box) => {
    box.checked = tick;
  });
  countTicks(form);
});

htmx.onLoad((content) => {
  content.querySelectorAll("[data-detected-form]").forEach((form) => {
    form.querySelectorAll("[data-select-all]").forEach((toggle) => {
      toggle.hidden = false;
    });
    countTicks(form);
  });
});
