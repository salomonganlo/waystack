# UI Prototype

Generate **several radically different UI variations** on a single route, switchable from a floating bottom bar. The user flips between variants in the browser, picks one (or steals bits from each), then throws the rest away.

If the question is about logic/state rather than what something looks like, this is the wrong shape. Use [LOGIC.md](LOGIC.md).

## When this is the right shape

- "What should this page look like?" (e.g. the gap analysis or the learning path page)
- "I want to see a few options for this dashboard before committing to one."
- "Try a different layout for the skill profile screen."
- Any time the user would otherwise spend a day picking between three vague mockups in their head.

## Two sub-shapes: strongly prefer sub-shape A

A UI prototype is much easier to judge when it's **butting up against the rest of the app**: real header, real navigation, real data, real density. A throwaway route on its own is a vacuum: every variant looks fine in isolation. Default to sub-shape A whenever there's a plausible existing page to host the variants. Only reach for sub-shape B if the prototype genuinely has no nearby home.

### Sub-shape A: adjustment to an existing page (preferred)

The route already exists. Variants are rendered **on the same route**, gated by a `?variant=` query param. The existing hooks, data loading, and path params all stay. Only the component swaps. This is the default; pick it unless there's a specific reason not to.

If the prototype is for something that doesn't yet have a page but *would naturally live inside one* (a new section of the profile page, a new card on the path page, a new step in an existing flow), it's still sub-shape A. Include the variants inside the host page.

### Sub-shape B: a new page (last resort)

Only use this when the thing being prototyped genuinely has no existing page to live inside (e.g. an entirely new top-level surface, or a flow that can't be embedded anywhere sensible).

Create a **throwaway route** following the layout the website already uses (a folder in `frontend/src/pages/` with its `routes.tsx`). Don't invent a new top-level structure. Name it so it's obviously a prototype (`prototype` in the path and in every filename). Same `?variant=` pattern.

Before reaching for sub-shape B, sanity-check: is there really no existing page this could be embedded in? An empty route hides design problems that a populated one would expose.

In both sub-shapes the floating bottom bar is identical.

## Process

### 1. State the question and pick N

Default to **3 variants**. More than 5 stops being radically different and starts being noise, so cap there.

Write down the plan in one line, as a comment at the top of the host page:

> `// PROTOTYPE: delete before /commit. Three variants of the roadmap page, switchable via ?variant=, on its own address.`

This works whether the user is here to push back or not.

### 2. Generate radically different variants

Draft each variant as its own component, e.g. `PrototypePathA.tsx`, `PrototypePathB.tsx`, `PrototypePathC.tsx`. Hold each one to:

- The page's purpose and the data its hooks already read.
- The website's existing styling (`src/ui.tsx`) and the rules of `frontend/README.md`.
- A one-line `// Variant B: sidebar layout` comment naming the idea.

Variants must be **structurally different**: different layout, different information hierarchy, different primary affordance, not just different colours. Three slightly-tweaked card grids isn't a UI prototype, it's wallpaper. If two drafts come out too similar, redo one with explicit "do not use a card grid" guidance.

### 3. Wire them together

The page reads the variant from its address and draws the matching component:

```tsx
// PROTOTYPE: delete before /commit
const VARIANTS = { a: PrototypePathA, b: PrototypePathB, c: PrototypePathC };

function PathVariants(props: PathProps) {
  const [query] = useSearchParams();
  const key = query.get("variant") ?? "a";
  const Variant = VARIANTS[key as keyof typeof VARIANTS] ?? PrototypePathA;
  return (
    <>
      <Variant {...props} />
      {import.meta.env.DEV && <PrototypeSwitcher current={key} />}
    </>
  );
}
```

For sub-shape A (existing page): keep all the existing data loading in the page; only the component changes per variant.

For sub-shape B (new page): the throwaway route under `/prototype/<name>` uses the same pattern.

### 4. Build the floating switcher

A single component, `PrototypeSwitcher.tsx`: a small fixed-position bar at the bottom-centre of the screen with three pieces:

- **Left arrow**: a link to the previous variant (wraps around).
- **Variant label**: the current variant key and its one-line name, e.g. `B (Sidebar layout)`.
- **Right arrow**: a link to the next variant (wraps around).

Behaviour:

- The arrows are `<Link>`s to `?variant=<key>`, so the variant is shareable and reload-stable.
- Keyboard: a small effect maps `←` and `→` to the arrows. Don't intercept arrow keys when an `<input>`, `<textarea>`, or `[contenteditable]` is focused.
- Visually distinct from the page (e.g. high-contrast pill, subtle shadow) so it's obviously not part of the design being evaluated.
- Shown only under `import.meta.env.DEV`, so the bar never gets into a build.

### 5. Hand it over

Surface the URL (and the `?variant=` keys). The user will flip through whenever they get to it. The interesting feedback is usually **"I want the header from B with the sidebar from C"**, which is the actual design they want.

### 6. Capture the answer and clean up

Once a variant has won, capture the answer the way the [SKILL](SKILL.md) describes: if it settles a real choice, record it (which variant, the ones rejected, and why). Then clean up before any `/commit`:

- **Sub-shape A**: rewrite the winner properly into the existing page; delete the losing components, the switcher, and the `variant` plumbing.
- **Sub-shape B**: promote the winning variant to a real page; delete the throwaway route, its components, and the switcher.

Nothing marked `prototype` is ever committed: `grep -ri prototype app/ frontend/src/` should come back empty before you call `/commit`. Variant components and a switcher left in the codebase rot fast and confuse the next reader.

## Anti-patterns

- **Variants that differ only in colour or copy.** That's a tweak, not a prototype. Real variants disagree about structure.
- **Sharing too much markup between variants.** A shared header is fine; a shared layout component defeats the point. Each variant should be free to throw out the layout.
- **Wiring variants to real mutations.** Read-only prototypes are fine. If a variant needs to mutate (a mutation hook), point it at a stub: the question is "what should this look like", not "does the backend work".
- **Promoting the prototype directly to production.** The variant code was written under prototype constraints (no tests, minimal error handling). Rewrite it properly, test-first, when you fold it in.
