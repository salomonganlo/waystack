# The website signs in with a server-side session

After Logto confirms who someone is, FastAPI creates a session and the browser gets only a cookie with a random value. The React website never holds a Logto or access token, so injected script has none to steal. The website reaches the JSON API at `/api` on its own address, which keeps the cookie on one host and needs no CORS. Connected assistants use the MCP address with access tokens instead.

## Considered options

- **Tokens kept by the React app:** saves the session table, but a script injection could take the tokens and use them from elsewhere.
- **The API on its own address for the browser too:** a cleaner split, but it needs CORS and cookies shared across subdomains.

## Consequences

- A session table is added; signing out deletes the row and also ends the Logto session.
- Cookie requests keep the CSRF check. A request with an `Authorization` header is judged by its token alone and never falls back to the cookie.
- Downloading data and deleting an account need a website session, never an assistant's token.
