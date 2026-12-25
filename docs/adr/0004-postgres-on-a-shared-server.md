# Self-hosted Postgres on a shared server

The website, API and MCP server will write at the same time, which suits Postgres better than SQLite. To keep yearly costs low, Waystack runs on a server shared with another product, with its own containers, private network, Postgres instance and passwords.

## Considered options

- **Managed Postgres in the EU:** less to operate, but it adds a recurring cost.
- **Sharing the other product's Postgres:** would tie together the data, upgrades and failures of two products.

## Consequences

- We take on security updates, monitoring and restores. Encrypted backups go to a different company every night.
- A server failure or break-in affects both products.
- The requirements and the k6 load test in [hosting-requirements.md](../hosting-requirements.md) must pass before launch.
