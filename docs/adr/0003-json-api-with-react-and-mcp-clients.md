# A JSON API, with a React website and an MCP server on top

People should be able to use Waystack from its website or from an assistant they already have. FastAPI becomes a JSON API, the website becomes a separate React + TypeScript app, and an MCP server exposes the same application logic to assistants such as Claude and ChatGPT.

This replaces the Python-only rule and the HTMX interface (D1, D10).

## Considered options

- **Keep the HTMX pages and add an API and MCP beside them:** much less work, but each feature would need both a page route and an API route.

## Consequences

- The HTMX pages stay until the new website covers all five core capabilities; then they are removed. (Done on 27 December 2026, #304: the website is at `/`, and every address of the old pages opens the same page of it.)
- The website needs JavaScript, and building it needs Node; the old pages needed neither.
- Rules about skills, gaps and paths live in one place that the API and MCP server both call.
