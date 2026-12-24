# New decisions are recorded as ADRs; the worklog is frozen

Waystack began as a hackathon entry, and `.worklog/README.md` was its scored decision log, limited to 200 lines. The hackathon has ended and the project continues as a public product, so new decisions go in `docs/adr/`. The worklog stays as a read-only record of D1 to D44, and the `v0.0.4` tag stays as the version that was submitted.

## Consequences

- Rules that only served the competition are retired: decision trailers, session log export, submission checks and Python only.
- Rules that protect people and data stay: no secrets, no personal details, no force-push, migration checks and CI.
- Published history is never rewritten, so commit hashes in the worklog stay valid.
