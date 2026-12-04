# UI Prototype

Generate **several radically different UI variations** on a single route, switchable from a floating bottom bar. The user flips between variants in the browser, picks one (or steals bits from each), then throws the rest away.

If the question is about logic/state rather than what something looks like, this is the wrong shape. Use [LOGIC.md](LOGIC.md).

## When this is the right shape

- "What should this page look like?" (e.g. the gap analysis or the learning path page)
- "I want to see a few options for this dashboard before committing to one."
- "Try a different layout for the skill profile screen."
- Any time the user would otherwise spend a day picking between three vague mockups in their head.

## Two sub-shapes: strongly prefer sub-shape A

A UI prototype is much easier to judge when it's **butting up against the rest of the app**: real base template, real navigation, real data, real density. A throwaway route on its own is a vacuum: every variant looks fine in isolation. Default to sub-shape A whenever there's a plausible existing page to host the variants. Only reach for sub-shape B if the prototype genuinely has no nearby home.

### Sub-shape A: adjustment to an existing page (preferred)

The route already exists. Variants are rendered **on the same route**, gated by a `?variant=` query param. The existing dependencies, data loading, and path params all stay. Only the template partial swaps. This is the default; pick it unless there's a specific reason not to.

If the prototype is for something that doesn't yet have a page but *would naturally live inside one* (a new section of the profile page, a new card on the path page, a new step in an existing flow), it's still sub-shape A. Include the variants inside the host template.

### Sub-shape B: a new page (last resort)

Only use this when the thing being prototyped genuinely has no existing page to live inside (e.g. an entirely new top-level surface, or a flow that can't be embedded anywhere sensible).

Create a **throwaway route** following the router and template layout the app already uses. Don't invent a new top-level structure. Name it so it's obviously a prototype (`prototype` in the path and in every filename). Same `?variant=` pattern.

Before reaching for sub-shape B, sanity-check: is there really no existing page this could be embedded in? An empty route hides design problems that a populated one would expose.

In both sub-shapes the floating bottom bar is identical.

## Process

### 1. State the question and pick N

Default to **3 variants**. More than 5 stops being radically different and starts being noise, so cap there.

Write down the plan in one line, as a Jinja comment at the top of the host template:

> `{# PROTOTYPE: delete before /commit. Three variants of the path page, switchable via ?variant=, on the existing /path route. #}`

This works whether the user is here to push back or not.

### 2. Generate radically different variants

Draft each variant as its own Jinja2 partial, e.g. `_prototype_path_a.html`, `_prototype_path_b.html`, `_prototype_path_c.html`. Hold each one to:

- The page's purpose and the context data the route already passes.
- The app's existing styling (its CSS and base template) and HTMX conventions.
- A one-line `{# Variant B: sidebar layout #}` comment naming the idea.

Variants must be **structurally different**: different layout, different information hierarchy, different primary affordance, not just different colours. Three slightly-tweaked card grids isn't a UI prototype, it's wallpaper. If two drafts come out too similar, redo one with explicit "do not use a card grid" guidance.

### 3. Wire them together

The route reads the variant and passes it to the template; the template includes the matching partial:

```python
# pseudo-code, adapt to the app's router and dependencies
VARIANTS = ("a", "b", "c")  # PROTOTYPE: delete before /commit

@router.get("/path")
def path_page(request: Request, settings: SettingsDep, variant: str = "a"):
    data = ...  # existing data loading stays as is
    return templates.TemplateResponse(
        request,
        "path.html",
        {"data": data, "variant": variant, "variants": VARIANTS, "debug": settings.debug},
    )
```

```jinja
{% include "_prototype_path_" ~ variant ~ ".html" %}
{% if debug %}{% include "_prototype_switcher.html" %}{% endif %}
```

Validate `variant` against `VARIANTS` before building the template name.

For sub-shape A (existing page): keep all the existing data loading in the route; only the included partial changes per variant.

For sub-shape B (new page): the throwaway route under `/prototype/<name>` uses the same pattern.

### 4. Build the floating switcher

A single partial, `_prototype_switcher.html`: a small fixed-position bar at the bottom-centre of the screen with three pieces:

- **Left arrow**: a link to the previous variant (wraps around).
- **Variant label**: the current variant key and its one-line name, e.g. `B (Sidebar layout)`.
- **Right arrow**: a link to the next variant (wraps around).

Behaviour:

- The arrows are plain links to `?variant=<key>` (or `hx-get` with `hx-push-url="true"`), so the variant is shareable and reload-stable.
- Keyboard: a few lines of inline script map `←` and `→` to the arrows. Don't intercept arrow keys when an `<input>`, `<textarea>`, or `[contenteditable]` is focused.
- Visually distinct from the page (e.g. high-contrast pill, subtle shadow) so it's obviously not part of the design being evaluated.
- Shown only when a debug flag on the pydantic-settings `Settings` is on (included under `{% if debug %}`), so the bar never shows outside local development.

### 5. Hand it over

Surface the URL (and the `?variant=` keys). The user will flip through whenever they get to it. The interesting feedback is usually **"I want the header from B with the sidebar from C"**, which is the actual design they want.

### 6. Capture the answer and clean up

Once a variant has won, capture the answer the way the [SKILL](SKILL.md) describes: if it settles a real choice, record it with `/decision` (which variant, the ones rejected, and why). Then clean up before any `/commit`:

- **Sub-shape A**: rewrite the winner properly into the existing template; delete the losing partials, the switcher, and the `variant` plumbing in the route.
- **Sub-shape B**: promote the winning variant to a real route and template; delete the throwaway route, its partials, and the switcher.

Nothing marked `prototype` is ever committed: `grep -ri prototype app/` should come back empty before you call `/commit`. Variant partials and a switcher left in the codebase rot fast and confuse the next reader.

## Anti-patterns

- **Variants that differ only in colour or copy.** That's a tweak, not a prototype. Real variants disagree about structure.
- **Sharing too much markup between variants.** A shared header include is fine; a shared layout partial defeats the point. Each variant should be free to throw out the layout.
- **Wiring variants to real mutations.** Read-only prototypes are fine. If a variant needs to mutate (an `hx-post`), point it at a stub: the question is "what should this look like", not "does the backend work".
- **Promoting the prototype directly to production.** The variant code was written under prototype constraints (no tests, minimal error handling). Rewrite it properly, test-first, when you fold it in.
