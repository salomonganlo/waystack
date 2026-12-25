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
- [ ] Public hosting: planned across v0.0.5 to v0.0.7. See [hosting requirements](hosting-requirements.md) and [ADR 0002 to 0005](adr/).
- [ ] Let people add their own API key on the hosted site. This would change [ADR 0005](adr/0005-capped-ai-budget-and-no-stored-keys.md), so it needs its own decision.
