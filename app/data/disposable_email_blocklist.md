# Temporary-email domains

`disposable_email_blocklist.conf` is an unchanged copy of the file of that name from
[disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains).

- **Commit:** `a7b03dbc9bcd8ea7ce5ad892507096a4493fe56a`, copied on 2026-12-25
- **Domains:** 12731
- **SHA-256:** `bbb89cb45ca03baa21435d9da0f0323d4f9e31dc1c89aca645c5ef822a3b46ee`
- **Licence:** CC0 1.0 (`disposable_email_blocklist.LICENSE.txt`)

`app/domain/email_domains.py` reads it. Don't edit it by hand. To refresh it,
download the newer file, look at what changed, run
`uv run python scripts/update_email_blocklist.py PATH`, then update the lines above.
