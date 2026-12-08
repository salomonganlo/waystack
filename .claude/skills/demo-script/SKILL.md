---
name: demo-script
description: Write a timed script (≤3 minutes, screen recording only) for the demo video that shows all 5 core capabilities, the LLM failure fallback, and each extension. Use when preparing to record the demo.
---

# Demo script

1. Read CLAUDE.md, `docs/backlog.md` (built extensions) and the current routes/UI.
2. Reset the demo data right before recording, as the README and the manual test guide (`docs/testing/manual-test-guide.md`) do: `make seed` (local `waystack-dev.db`), `make seed-docker` (Docker app), or `make seed-docker-test` (the Docker test stack's own database: service `app-test`, port 8001). It loads three invented `@example.com` developers.
3. Write `docs/demo-script.md` with a table: time range → screen → action → what it proves. Each move to another demo developer is a "Switch developer" click in the header. Budget:
   - 0:00–0:15 intro: what Waystack does, stack (Python)
   - 0:15–0:45 skill profile (skills, levels, experience, goal)
   - 0:45–1:15 gap analysis from the skill graph; add and remove a skill
   - 1:15–1:40 learning path
   - 1:40–2:05 progress: complete a step → next step → change the goal → path updates
   - 2:05–2:40 agent feature: LLM on vs. off (dead provider) — fallback notice, app still works
   - 2:40–3:00 extensions, if any
4. Total ≤ 3:00. No client data, no real names, no keys visible on screen (close the env file, hide terminals that print env).
