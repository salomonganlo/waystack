// The path's own enrichment request ended without an answer (the server died or failed): its
// spinner would turn for good, so the text that offers a reload takes its place. The element
// itself stays: htmx keeps it when another answer redraws the path.

document.addEventListener("htmx:afterRequest", (event) => {
  const { elt, successful } = event.detail;
  if (successful || !elt.matches("[data-enrichment]")) return;
  elt.querySelector("[data-enrichment-waiting]").hidden = true;
  elt.querySelector("[data-enrichment-lost]").hidden = false;
});
