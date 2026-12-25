// An answer can arrive after the element that asked for it was redrawn: the AI text replaces
// the gap view while the market search still runs (#285). htmx 2.0.4 then swaps the answer
// into the old copy, which is no longer on the page, so nothing shows. This gives the late
// answer the page again:
//  - out-of-band parts are looked up from the element that asked, so it goes back on the page
//    while its answer is swapped in, and is removed before anything is painted;
//  - a target that was redrawn is found again by its id;
//  - `hx-swap` can come from a parent the element has lost, so it is read when it asks.

document.addEventListener("htmx:beforeRequest", (event) => {
  const { elt, etc } = event.detail;
  etc.swapOverride ??= elt.closest("[hx-swap]")?.getAttribute("hx-swap");
  // On the element itself: once it is off the page, its events no longer reach the document.
  elt.addEventListener("htmx:beforeOnLoad", putBack);
});

function putBack(event) {
  const { elt, target } = event.detail;
  // The path's own enrichment request is kept through every redraw (hx-preserve) until a
  // newer path version replaces it, which asks for its own text: this answer is out of date.
  if (event.target !== elt || elt.matches("[data-enrichment]")) return;
  if (!target.isConnected && target.id) {
    event.detail.target = document.getElementById(target.id) ?? target;
  }
  if (!elt.isConnected) {
    document.body.append(elt);
    elt.addEventListener("htmx:afterRequest", () => elt.remove(), { once: true });
  }
}
