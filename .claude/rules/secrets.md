# Secrets (always applies)

- Never read, print, write or echo the real env file, API keys, tokens or passwords — not in code, tests, logs, commit messages or chat. Hooks block it; don't try alternatives.
- New config value: add the name with an empty value to `.env.example` and a typed field to `app/config.py`; ask the user to put the real value in their own env file.
- Test fakes use obviously fake short values (`"test-key"`), or live in `tests/fixtures/`.
- Never store user-supplied keys in the database, cookies, or traces.
