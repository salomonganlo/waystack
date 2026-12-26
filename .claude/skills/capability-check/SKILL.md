---
name: capability-check
description: Verify the 5 core capabilities (skill profile, gap analysis, learning path, progress check, agent feature incl. LLM failure) still work. A regression check of the product: use before a release, after a change that touches several capabilities, and before starting an extension.
---

# Capability check

1. Run `uv run pytest tests/acceptance -q`. Each capability must have its file: `test_cap_profile.py`, `test_cap_gap.py`, `test_cap_path.py`, `test_cap_progress.py`, `test_cap_agent.py`. Missing file = failing capability.
2. Confirm the tests cover the sub-behaviours (read them; add missing ones test-first with the `tdd` skill):
   - profile: skills, levels, experience, goal of each type (role / project / new stack)
   - gap: starts from `skills.json`, parent hierarchy, add and remove skills, a goal stack missing from the graph
   - path: ordered steps for the gap
   - progress: step done → what's next → path changes (goal or skills change) and what changed
   - agent: LLM on changes the output; timeout / 500 / bad key / malformed output / all down → deterministic result + `ai_available=False`
3. Manual pass: start the app (`run` skill or the README command) and click through each capability once; with `LLM_PROVIDER` pointed at a dead endpoint, confirm the "AI unavailable" notice and that gap + path still render.
4. Report a table: capability → tests ✅/❌ → manual ✅/❌ → gaps. Don't release or start an extension until all are ✅.
