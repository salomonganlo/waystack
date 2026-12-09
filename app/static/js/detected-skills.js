// The detected skills form (#189). Without JavaScript it posts as it is, its buttons reading
// "Add the selected skills". With it, the buttons count what they add (the ticked new skills
// and the existing ones set to "Use suggested"), keeping that label at zero (#247), and
// "Select all / none" shows. Listening on the document, and `htmx.onLoad`, keep it working
// after an import swap.

const PLAIN_LABEL = "Add the selected skills";

function countTicks(form) {
  const ticks = form.querySelectorAll(
    'input[name="selected"]:checked, input[type="radio"][value="suggested"]:checked',
  ).length;
  const label = ticks
    ? `Add the ${ticks} selected skill${ticks === 1 ? "" : "s"}`
    : PLAIN_LABEL;
  form.querySelectorAll("[data-add-selected]").forEach((button) => {
    button.textContent = label;
  });
}

document.addEventListener("change", (event) => {
  const form = event.target.closest?.("[data-detected-form]");
  if (form && (event.target.name === "selected" || event.target.type === "radio")) {
    countTicks(form);
  }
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
