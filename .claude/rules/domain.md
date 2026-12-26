---
paths:
  - "app/**"
  - "skills.json"
  - "tests/acceptance/**"
---

# Domain rules

- `skills.json` is the skill graph (`id`, `name`, `parent_id`); the app loads it once at startup and never writes it. An ID never disappears or names another skill (`scripts/check_skill_ids.py`), because saved data holds IDs. A parent may be listed after its child — build the index before resolving parents.
- Gap analysis starts from the graph: goal skills (and their ancestors when relevant) minus profile skills at the required level. The user can add or remove skills from the gap; skills not in the graph (e.g. Rust, Elixir, LangGraph) are stored in the `custom_skills` table, one row per developer and name; a developer's own skill never goes into `skills.json`. Read them by `developer_id`: nobody sees another developer's custom skill.
- A goal is one of: role, project, new stack.
- Progress: a step is done when the user marks it (or evidence is recorded); the app then says what comes next; when the goal or skills change, recompute the path and say what changed (kept, added, dropped steps).
- Demo and seed data are invented (`@example.com` users). No client names, client code or client data anywhere.
