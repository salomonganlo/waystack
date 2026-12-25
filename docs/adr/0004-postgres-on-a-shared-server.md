# Self-hosted Postgres on a shared server

The website, API and MCP server will write at the same time, which suits Postgres better than SQLite. To keep yearly costs low, Waystack runs on a server shared with another product, with its own containers, private network, Postgres instance and passwords.

## Considered options

- **Managed Postgres in the EU:** less to operate, but it adds a recurring cost.
- **Sharing the other product's Postgres:** would tie together the data, upgrades and failures of two products.
- **SQLite for local use, Postgres when hosted:** nothing to install to try Waystack, but every migration, insert and race would have to work on two databases for ever.

## Moving from SQLite

- Postgres is the default, for local use too, since the whole test suite passed on Postgres 18. SQLite stays supported and tested for one more release, then its support is removed.
- An existing `waystack-dev.db` is never touched: the app says at startup that it is there, and `DATABASE_URL=sqlite:///waystack-dev.db` keeps using it (`make dev` never resets it; `make seed` does). There is no script to copy its data for now.
- The app's own Docker image (`make up`) keeps its SQLite volume until then.

## Consequences

- Running Waystack locally needs Docker; until SQLite is removed, the setting above works without it.
- We take on security updates, monitoring and restores. Encrypted backups go to a different company every night.
- A server failure or break-in affects both products.
- The requirements and the k6 load test in [hosting-requirements.md](../hosting-requirements.md) must pass before launch.
