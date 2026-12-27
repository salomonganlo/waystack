# Decisions that are hard to reverse are ADRs; the worklog continues without its upkeep

Waystack began as a hackathon entry, and `.worklog/README.md` was its scored decision log, limited to 200 lines. The hackathon has ended and the project continues as a public product. A decision that is hard to reverse, surprising without context and a real trade-off now goes in `docs/adr/`. Other real choices stay in the worklog, whose limit rises to 500 lines. The `v0.0.4` tag stays as the version that was submitted.

We first planned to freeze the worklog at D44. The owner chose to raise its limit instead: the size was the obstacle, not the log.

## Consequences

- A decision is recorded in one place, never both. Where an ADR reverses a worklog entry, the ADR wins.
- The upkeep is retired: decision trailers and the worklog's commit lists. So is Python only. The submission checks, skills and auditor stay.
- The redacted session logs in `agent-logs/` stay: they show how the project was built with an agent. New ones are no longer exported since 26 December (D66).
- Rules that protect people and data stay: no secrets, no personal details, no force-push, migration checks and CI.
- Git history is never rewritten, published or not, so commit hashes in the worklog stay valid.
