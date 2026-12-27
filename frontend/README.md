# The website

React + TypeScript, served by FastAPI at `/app` (ADR 0003). It has the profile picker, the header, the skill profile with the GitHub import and the goals, the skill map and the roadmap (gap, path and progress); its other pages lead to the HTMX pages, which stay the main ones until this website covers all five capabilities.

`make dev` starts it at <http://127.0.0.1:5173/app/> and reloads it as you edit. `make website` builds it into `dist/`. `make test-website` runs all its checks. You need Node 24.

## Where things go

| What | Where |
| --- | --- |
| A page | `src/pages/<area>/`, and its address in that folder's `routes.tsx`. Replace the `StillInOldPages` element there. |
| Reading and changing data | the generated hooks: `import { useGetProfile } from "../../api/generated"`. After a change to `app/api/v1/`, run `make openapi` and commit `openapi.json`. The generated files are not committed. |
| Who is signed in, local or hosted | `useSession()` |
| Cards, buttons, forms, loading and errors | `src/ui.tsx`. They look as `app/templates/_ui.html`. |
| A notice | `useNotify()` with `aiNotice(answer)`, in `src/notices.tsx` |
| Asking before unsaved answers are lost | `useUnsaved(…)` in the form, `useLeaving()` for what leaves without a link, in `src/unsaved.tsx` |
| Unit tests: logic without a page | `src/**/*.test.ts` |
| Browser tests | `e2e/<area>.spec.ts`, with `e2e/helpers.ts` |

Packages are installed with `npm ci --ignore-scripts`: use `npm install --ignore-scripts` to add one.

## Rules

- **No slow or paid work in a `GET`.** Every query on screen is read again after each change, when the window gets the focus back, and after a failure. An AI or search call belongs in a mutation.
- **After a change, everything on screen is read again** (`src/api/queryClient.ts`), the header included, and the mutation is pending until then. So don't write an answer into the query cache: an old one could replace a newer one.
- **Another developer means a new page load.** `App` sees that someone else is signed in, here or in another tab, and loads the site again, so no data, notice or late answer of the former developer is left (#207). A page that Back brings from the browser's memory is empty and loaded again too (`main.tsx`). Keep nothing of a developer in the browser's storage.
- **Another address is another page:** `App` starts a page afresh when the path changes, also from one roadmap to the next, so nothing typed, shown or answered late for the first reaches the second. A change after `?` or `#` keeps the page. To keep something between addresses, put it in the address or in Waystack.
- **Read with `<Loaded query={…}>`**, which shows loading and failure; say yourself what an empty list means. Call the hook on its own line first.
- **Write with `<Form>` and `<TextField name="…">`**: the name is the API's field name, so a refused field is marked by itself. What was typed stays.
- **A form with answers worth keeping calls `const saved = useUnsaved(isTyped)`**, and `saved()` once they are stored, before it goes to another page. Don't use the router's `useBlocker` yourself: it allows one at a time.
- **Nothing inline, nothing from elsewhere:** no inline script, no address of a third party. The hosted site's content policy refuses them.
- **Two quick clicks send one request:** `Button` and `Form` see to it (`src/oneRequest.tsx`), as `isPending` is only known after a render. Put `<OneRequest>` around buttons of which only one may send at a time.
- **Links:** `<Link to="/profile">` inside the website; a plain `<a href>` for FastAPI's own addresses, such as `/auth/login`.
- **Every browser test runs twice**, wide and 375 px. Call `expectGoodPage(page)` in each state worth it: axe finds no mistake, and nothing is wider than the screen. The tests share one database, so make a new developer with `signInAsNew(page)`. AI, search and GitHub calls always fail there; answer them with `page.route()` to test a success.
