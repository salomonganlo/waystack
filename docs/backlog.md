# Extensions backlog

Only after `/capability-check` passes for all 5 core capabilities. Each extension built goes into the worklog "About your build" table and is shown in the demo video.

- [ ] Skill IQ / LevelSets-style level check: LLM-generated 3–5 multiple-choice questions to verify a claimed level; fixed question bank as fallback.
- [ ] OpenClassrooms-style capstone: each roadmap ends with one project brief combining its step skills.
- [ ] OLI / LearnLab-style mastery estimate: per-skill mastery % from checkpoint reviews (simple knowledge tracing), shown as a bar.

## Later ideas (after v0.0.3)

Not planned for v0.0.2 or v0.0.3; each needs its own grilling or decision before work starts.

- [ ] Soft-skill book recommendations per roadmap. Needs its own grilling first.
- [ ] In-app tutor chat per step, beside the AI pairing tip.
- [ ] LLM plain-words sentence on top of the computed minimum-sample explanation.
- [ ] Separate intent field on a goal (job, build, curiosity), instead of deriving it from the goal type and the "job or build?" follow-up question.
- [ ] DOCX CV input.
- [ ] OCR for scanned CVs (v0.0.3 refuses them with "paste your CV text instead").
- [ ] Store CVs in S3/MinIO. This reverses the memory-only rule for CVs, so it needs its own decision first: consent, retention and deletion, encryption, access keys via env, and what re-import gains.
- [ ] Public hosting. Today the app is local-only by design (D3: no sign-in, a profile picker), so on a public address anyone could act as any profile, see every email, and spend the server's LLM and Tavily keys. Hosting needs its own grilling and decisions first: real sign-in (reverses part of D3), HTTPS with `SESSION_HTTPS_ONLY=true` and a fixed `SESSION_SECRET`, per-user quotas and rate limits on the AI routes, request body limits on every route, and whether SQLite still fits or Postgres replaces it.
