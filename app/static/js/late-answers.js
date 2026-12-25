// An answer can arrive after the element that asked for it was redrawn: the AI text replaces
// the gap view while the market search still runs (#285). htmx 2.0.4 then swaps the answer
// into the old copy, which is no longer on the page, so nothing shows. This gives the late
// answer the page again:
//  - out-of-band parts are looked up from the element that asked, so it goes back on the page
//    while its answer is swapped in, and is removed before anything is painted;
//  - a target that was redrawn is found again by its id;
//  - `hx-swap` can come from a parent the element has lost, so it is read when it asks.
// A late answer with an older path version than the page shows is ignored. Two answers with
// the same version cannot be told apart: the last to arrive shows.

document.addEventListener("htmx:beforeRequest", (event) => {
  const { elt, etc } = event.detail;
  etc.swapOverride ??= elt.closest("[hx-swap]")?.getAttribute("hx-swap");
  // On the element itself: once it is off the page, its events no longer reach the document.
  elt.addEventListener("htmx:beforeOnLoad", putBack);
});

function isOlderThanPage(answer) {
  const answered = answer.match(/data-path-version="(\d+)"/)?.[1];
  const shown = document.querySelector("[data-path-version]")?.dataset.pathVersion;
  return Number(answered) < Number(shown); // false when either has no version
}

function putBack(event) {
  const { elt, target, xhr } = event.detail;
  // The path's own enrichment request is kept through redraws (hx-preserve) until the page
  // shows a newer path version, which asks for its own text, or this one's stored text. Its
  // answer is then dropped: at most an updated AI notice is missing until a reload.
  if (event.target !== elt || elt.matches("[data-enrichment]")) return;
  if (!elt.isConnected && isOlderThanPage(xhr.responseText)) {
    event.preventDefault(); // htmx swaps nothing
    return;
  }
  if (!target.isConnected && target.id) {
    event.detail.target = document.getElementById(target.id) ?? target;
  }
  if (!elt.isConnected) {
    document.body.append(elt);
    // The second when the swap throws: htmx then never sends the first.
    for (const end of ["htmx:afterRequest", "htmx:onLoadError"]) {
      elt.addEventListener(end, () => elt.remove(), { once: true });
    }
  }
}
