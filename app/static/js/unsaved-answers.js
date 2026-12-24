// Ask before leaving a page with unsaved answers (#187). A form opts in with
// `data-warn-unsaved`; typing in it marks it dirty, and while a dirty form is still on the
// page, leaving it asks the browser's "leave this page?". Submitting the form, as a plain
// submit or as an htmx request, clears it. Without JavaScript nothing changes.

const dirtyForms = new Set();

function warnedForm(element) {
  return element instanceof Element ? element.closest("form[data-warn-unsaved]") : null;
}

document.addEventListener("input", (event) => {
  const form = warnedForm(event.target);
  if (form) dirtyForms.add(form);
});

// Capture: runs before htmx's own submit handler, which cancels the browser's submit.
document.addEventListener("submit", (event) => dirtyForms.delete(event.target), true);

// An htmx request from a form or one of its buttons (a button's hx-post sends no submit
// event) saves the answers too.
document.addEventListener("htmx:beforeRequest", (event) => {
  dirtyForms.delete(warnedForm(event.detail.elt));
});

window.addEventListener("beforeunload", (event) => {
  // A form htmx swapped away took its answers with it: it no longer counts.
  if (![...dirtyForms].some((form) => form.isConnected)) return;
  event.preventDefault();
  event.returnValue = ""; // older browsers show the prompt only with this set
});
