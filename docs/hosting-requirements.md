# Hosting requirements

What must be true before Waystack opens to the public. Status: **draft**, from the public hosting
grilling. Built so far: hosted mode (`APP_MODE=hosted`), its startup refusals, accounts with sign-in
through Logto, the download and deletion of someone's data, and the MCP process; all of Logto's part tested with an
invented sign-in service only.

Items marked *(estimate)* are starting values; the load test confirms or changes them.

## What runs

| Part | Role | Public? |
| --- | --- | --- |
| Reverse proxy | HTTPS, request size and rate limits | Yes, ports 80 and 443 only |
| Frontend | React + TypeScript website | Through the proxy |
| API | FastAPI | Through the proxy |
| MCP server | A process of its own from the same image, with the same application logic | Through the proxy, on its own address |
| Logto (open source, self-hosted) | GitHub, Google and email + password sign-in; OAuth for MCP clients | Sign-in address through the proxy; admin console private |
| Postgres | One database for Waystack, one for Logto, separate users | No |
| Backup job | Nightly encrypted copy to a different company | No |

The server may be shared with another product. Waystack then keeps its own containers, private
network, volumes, Postgres instance and passwords.

## Server

Free capacity for Waystack, **on top of** what other products on the server already use:

| Resource | Minimum *(estimate)* | Recommended *(estimate)* |
| --- | --- | --- |
| CPU | 2 vCPU | 4 vCPU |
| Memory | 4 GB | 8 GB |
| Disk | 40 GB SSD | 80 GB SSD |

For scale: today's app uses about 195 MB in one process on a development Mac after 100 light requests.
Logto, Postgres and the MCP server have not been measured.

- [ ] Located in the EU.
- [ ] Linux release that still gets security updates, with automatic security updates on.
- [ ] Docker with Compose. Every container has a memory limit, a CPU limit, a health check and a restart policy.
- [ ] Memory and CPU limits also set on the other product, so neither can starve the other.
- [ ] Firewall opens 80 and 443 only. SSH uses keys, not passwords, and is restricted.
- [ ] Database ports are never published on the server's public address.

## Addresses and HTTPS

- [ ] Separate addresses for the website, the MCP server, and sign-in. The website reaches the JSON API at
      `/api` on its own address (ADR 0006).
- [ ] Valid certificates that renew automatically; HTTP redirects to HTTPS.
- [ ] The app sends the browser security headers itself (`app/hosting.py`), in hosted mode only: a
      Content-Security-Policy that loads the site's own files only and lets no other site frame it, HSTS for
      two years, and the usual others. The proxy passes them on and adds none of its own: a second
      Content-Security-Policy applies on top of the first. Once a browser has seen the site, it refuses
      plain HTTP for this name for two years. The proxy's own error pages do not have the headers.
- [ ] Signing out works in Chrome and in Firefox with the real Logto: the policy's `form-action` allows the
      origin of `OIDC_ISSUER` only, and Chrome also applies it to where a form is redirected.
- [ ] Each developer can import from GitHub 5 times an hour (`GITHUB_IMPORTS_PER_HOUR`). `GITHUB_TOKEN` is
      set: without it GitHub allows the whole server 60 requests an hour, less than one import can take.
- [ ] Secure cookies on, and a fixed session secret. Hosted mode refuses to start without
      `SESSION_HTTPS_ONLY=true` and a `SESSION_SECRET` of at least 32 characters.
- [ ] The operator knows what changing `SESSION_SECRET` does: everyone is signed out, and people who deleted
      their account this month and sign up again get a new AI allowance once, because the key of the email
      fingerprints comes from it. So does, once, a second account with the address of a living account
      that has not signed in since the change. Fingerprints already stored still go at the end of the month.
- [ ] `APP_MODE=hosted`, and `ALLOWED_HOSTS` lists the site's names; any other `Host` gets a 400. The
      proxy passes on the browser's `Host`: one that replaces it with `127.0.0.1`, as nginx does by
      default for `proxy_pass http://127.0.0.1:...`, would get past local mode's
      host check. A health check inside the container sends one of the allowed names as `Host`.
- [ ] The MCP process runs from the website's image with another command,
      `uvicorn --factory app.mcp.hosted:serve --host 0.0.0.0 --port 8000`. It gets `APP_MODE=hosted`,
      `DATABASE_URL`, `OIDC_ISSUER` and `MCP_PUBLIC_URL` (its address, ending in `/mcp`), and none of the
      AI, search, session or Logto secrets. It refuses to start without the first four. Of the optional
      settings it also reads `SENTRY_*`, `DATABASE_BUSY_TIMEOUT_SECONDS`, `SKILL_GRAPH_PATH` and the
      limits; give it the same values as the website. It never migrates the database, so it starts
      after the website's migrations have run. The proxy sends it `/mcp` and
      `/.well-known/oauth-protected-resource/mcp` with the caller's `Host`; any other name gets a 400.
- [ ] `PUBLIC_URL` is the website's address. A sign-in started under another allowed name moves there first.
- [ ] The proxy's access log leaves out the query string of `/auth/callback`: it holds the sign-in
      code, which works once, for a short time, and only with Waystack's secret. The app's own access
      log leaves out every query string.
- [ ] The API accepts browser requests only from the Waystack website address; no other origin is allowed.

## Sign-in

- [ ] Logto pinned to an exact version, never `latest`. `ENDPOINT` set to the final sign-in address
      before the first real user: it sets the token issuer. `TRUST_PROXY_HEADER=1` behind the proxy.
- [x] No account without a verified email. Known temporary-email domains refused.
- [ ] Lockout after repeated failed sign-ins, and breached-password checks, both on.
- [ ] GitHub and Google app registrations owned by the project.
- [ ] Emails sent through an email service, with SPF, DKIM and DMARC set.
- [x] Waystack gives each developer its own ID and links the Logto ID to it.
- [ ] A developer can reach only their own data. Tests cover every route and MCP tool with a second account.
- [x] The profile picker exists in local mode only. Local mode refuses to start with a hosted setting.

**What to set up in Logto.** `<PUBLIC_URL>` and `<ENDPOINT>` are the website's and Logto's addresses.

- [ ] An application of type **Traditional web**. Redirect URI: `<PUBLIC_URL>/auth/callback`. Post
      sign-out redirect URI: `<PUBLIC_URL>/`, with the slash. Both exactly, and no others.
- [ ] Its ID and secret in `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`; `OIDC_ISSUER` is `<ENDPOINT>/oidc`.
- [ ] Sign-up with an **email address, verified by a code**, and a password. No sign-up with a user name
      or a phone number only: Waystack opens no account without a verified email.
- [ ] GitHub and Google as social connectors, asking for the email address. Social sign-up must also
      ask for a verified email when the connector gives none. GitHub only after the check below.
- [ ] Checked whether people can change their email in Logto by themselves (its account center or Account
      API), and only to an address verified by a code. Waystack takes the new one at the next sign-in, and
      the AI use stays with the old address too. Each verified address has its own allowance, so
      a changed one gives no more than a second sign-up would.
- [ ] No users created by hand in the console: Logto calls any main email verified, a typed one included.
- [ ] An **API resource** whose identifier is exactly `MCP_PUBLIC_URL`, with the permissions
      `waystack:read` and `waystack:write`, for the assistants people connect.
- [ ] **Custom token claims** for user access tokens (ADR 0007), exactly this script. Without it, Waystack
      refuses every assistant:

      ```js
      const getCustomJwtClaims = async ({ token }) => ({
        waystack_grant: token.grantId,
        waystack_grant_type: token.gty,
      });
      ```

- [ ] An alert on `ERROR` log lines of `app.mcp.hosted`: this script is missing or not whole. The MCP process
      says so at the first call it concerns, and only once until it stops. So after each release and each
      change in Logto: restart the MCP process, connect one assistant, and look at the log then and again
      after the assistant's first refresh (about an hour later).
- [ ] The clocks of Waystack's and Logto's servers are synchronised (NTP). Waystack compares when Logto made a
      token with when the assistant was removed. With Logto's clock ahead, a token made just before the
      removal can pass for a later one, and every new token is refused from 5 seconds on; with it behind,
      an assistant connected again soon after its removal is refused, and must be connected once more.

- [ ] Assistants connect as "dynamic apps", by the address of their description. No assistant is registered
      by hand: it could not be connected again after its access was removed, until Logto ended its grant.
- [ ] Tried with a real Logto and an invented account (#257, #305): an access token holds `client_id`,
      `waystack_grant` and `waystack_grant_type`, which is `authorization_code` at first and
      `authorization_code refresh_token` after a refresh, while the other two stay the same; connecting the same assistant again in the
      same browser gives another `waystack_grant`; after "Remove access" the grant is gone in Logto too,
      and the assistant asks to be connected again, which works.
- [ ] A second application, of type **Machine-to-machine**, with which Waystack deletes the Logto user of
      someone who deletes their account. Its ID and secret in `LOGTO_MANAGEMENT_APP_ID` and
      `LOGTO_MANAGEMENT_APP_SECRET`. Its role has the fewest permissions the pinned version accepts:
      - `delete:users`, and `read:users` and `update:users` to end the grants of a removed assistant,
        of the Logto Management API and nothing else, on a version that takes them;
      - on **1.47.0**, `all` of that API: this version refuses any other token. The secret can then change
        everything in Logto, so it is guarded like the database password, and the role is reduced to
        those three after the upgrade. Waystack asks for `all` too and gets what the role has.
        With `delete:users` alone, deletions work and nothing is reported at the start, but Logto is never
        told of a removed assistant: each removal logs a `WARNING` of `app.your_account`, and Waystack
        still refuses the assistant.
- [ ] Tried with a real Logto and an invented account: "Sign in again to delete" asks for the password
      again although the browser is signed in, for social sign-in too, and the deletion removes the user.
      If Logto does not ask or does not say when (`auth_time`), Waystack refuses and nobody can delete.
- [ ] `PRIVATE_KEY_ROTATION_GRACE_PERIOD` above 300 (seconds; Logto's default is 0). Waystack keeps the
      signing keys for up to 5 minutes, so a new key must be published before Logto signs with it.
- [ ] Waystack's server can reach `<ENDPOINT>` over HTTPS. If it can't, nobody can sign in; people already
      signed in carry on.

**Before GitHub sign-in goes live: can an unverified address take over an account?** Waystack trusts
Logto's `email_verified`, but Logto 1.47.0 reports it for any main email. Its GitHub connector takes the
public address of the GitHub profile first, without checking that it is verified. Logto may also offer to
link a new social identity to the existing user with the same address. Together, someone who puts a
victim's address on their own GitHub profile could be linked to the victim's Logto user, get the same
`sub`, and so **open the victim's Waystack account**. Try both with a real Logto and invented accounts:

- [ ] A GitHub account with an unverified address: that address does not arrive as a verified email.
- [ ] The same GitHub account, with the address of an existing email-and-password user: it cannot be linked
      to that user without proof that the address is theirs.
- [ ] If either is possible, GitHub is left out, or a connector is used that sends only the verified
      primary address.

**Trial before building on Logto.** On the self-hosted version, check that:

- [ ] Claude and ChatGPT both connect to a test MCP server, and stay connected after the token refreshes.
      This uses Logto's "dynamic app" feature, which needs its SSRF protection left on.
- [ ] Tokens are issued for the Waystack API only, and the API refuses any others.
- [ ] Accounts, including protected passwords, survive a backup and restore onto a clean machine.

## Database

- [x] Hosted mode refuses to start on SQLite.
- [ ] A supported Postgres version. Logto documents version 14 and says higher ones usually work but
      are not guaranteed, so test the chosen version in the trial.
- [x] Waystack's SQLite-only inserts, partial indexes and migrations ported and tested on Postgres.
- [ ] On the hosted site, migrations run once per release, before the new version starts. Local mode keeps
      upgrading at startup.

## AI and search limits

- [ ] AI and Tavily together cost at most **100 (USD or EUR) a year**, split into monthly and daily limits
      (ADR 0005).
- [x] The app enforces the limit before each call.
- [ ] Provider-side spending limits are set as a second barrier.
- [x] Each developer has an allowance and a rate limit.
- [x] AI features need a signed-in, verified account.
- [x] At a limit, the fixed fallback shows with a notice that says why.
- [ ] No one's own API key is stored. MCP users bring their own assistant; people who clone the
      project put their key in their local environment file.

## Privacy

- [x] Developers can download their data and delete their account themselves at any time, on "Your
      account" or through the API; also when Waystack refuses their email today.
- [x] Deletion is final and takes effect immediately in Waystack, after a download is offered. Logto comes
      right after. If it does not answer, Waystack tries again by itself with growing waits, up to 6 hours
      apart, and refuses that person's sign-in meanwhile.
- [x] Neither signing up again after a deletion nor changing the email gives a new AI allowance: it belongs
      to the address, in capital or small letters. When an account gets another email or is deleted, this
      month's calls in the ledger get a keyed fingerprint (HMAC-SHA256) of the email they were made with,
      which is **still personal data**, until the calendar month ends (UTC). The app then removes it, at its
      next look (every 30 seconds) or its next start; a backup can hold it for up to 30 days more. "Your
      account" says so before the deletion, and the privacy notice says the same, also for a changed email.
      Whoever gets the address within the month starts with the use so far, and sees a percentage only.
- [ ] An alert on `ERROR` log lines of `app.account_deletion`: a deletion that Logto has not done after an
      hour; a wrong ID, secret or role of the machine-to-machine application, also soon after each start;
      deleted accounts of another `OIDC_ISSUER`.
- [ ] Logto's audit log keeps the deleted user's ID, address and browser: rows older than 30 days are
      deleted from it by a scheduled job. Backup copies expire within 30 days.
- [ ] The AI providers and Tavily keep what they were sent (goals, evidence, descriptions, search terms) by
      their own rules, outside a deletion. "Your account" says so; the privacy notice links those rules.
- [ ] The operator knows that disabling or deleting a user **in Logto** does not end their Waystack
      session, which lasts up to 30 days. "Sign out everywhere" on "Your account" is for the user
      themselves; for anyone else, their `web_session` rows are deleted by hand:
      `DELETE FROM web_session WHERE developer_id = (SELECT developer_id FROM account WHERE subject = '<Logto user ID>')`.
- [x] Developers can list the assistants they connected and remove one, through the API; it is refused on its
      next call, whether or not Logto answers (ADR 0007). The page for it comes with the new "Your account".
- [x] A custom skill is visible only to the developer who added it (#260).
- [ ] After 12 months without any use, through a connected assistant included, a warning email is sent; the account is deleted 30 days later.
- [ ] A restore from backup applies again any deletions made since that backup (next section).
- [ ] The privacy notice says what is stored, where, and for how long, and that goals and evidence go to the
      AI provider and search terms go to Tavily.
- [ ] LangSmith tracing is off, because traces hold goals and evidence. Hosted mode refuses to start with it.

## Backups and recovery

- [ ] Nightly encrypted backups of both databases, stored with a different company in the EU and deleted
      within 30 days. The key is kept elsewhere.
- [ ] Each night Logto's database is backed up first, then Waystack's. The other way round, an assistant first
      connected between the two and removed later would come back after a restore: Logto still has its
      grant, and Waystack has no row for it to end.
- [ ] Logto's configuration and signing keys are included.
- [ ] Targets: lose at most 24 hours of data, and be back within 4 hours *(estimate)*.
- [ ] A full restore onto a clean machine done once before launch, then every three months.
- [ ] The deletion records are saved at least every hour and moved off the server at once, **apart from** the
      database's backup: `uv run python scripts/deletion_records.py --save deletions-<date and hour>.jsonl`.
      - Each run writes a file of its own, and the copies of the last 7 days are kept, never only the newest.
      - Each file holds Logto user IDs, so it is encrypted, and deleted after 7 days: "Your account" says that
        the note of a deletion stays for up to ten weeks (35 days in the database, then 30 in its backups;
        the copies are gone before that).
      - A run that fails (exit code other than 0) raises an alert. It leaves no file, or the earlier one.

**Before a restore, stop the hourly saving**, or it saves the old database's records as if they were the
newest. **After the restore, before the site opens again**, because the backup brings back people who have
deleted their account since, and assistants whose access they have removed since:

1. Restore both databases. Visitors stay out, but Waystack's server can reach Logto.
2. Start the app once, so that it brings the database up to date, but not the MCP process. In Waystack's
   database, end the access of every assistant; the MCP process may start an hour after the old Logto
   stopped, when no token from before the restore is valid any more (longer if Logto's tokens for the API live
   longer than its usual hour). People then connect their assistants
   again, and the public notice about the restore says so:
   `UPDATE assistant_approval SET removed_at = CURRENT_TIMESTAMP WHERE removed_at IS NULL`
3. `uv run python scripts/deletion_records.py --apply <newest copy>`, with the site's own `APP_MODE`,
   `SESSION_SECRET` and `OIDC_ISSUER`. It only shows whom it would delete. An empty or incomplete file is
   refused: take the copy before it.
4. The same with `--yes`. It deletes these people from Waystack again and keeps their AI use of this month
   as the deletion did; applying twice is fine. The running app then deletes them from Logto.
5. Wait until no row of `account_deletion` **with the configured `OIDC_ISSUER`** has an empty
   `sign_in_removed_at`. The app never works off the rows of another issuer: the script and the app's log
   say how many there are, and these people are deleted there by hand.
6. Start the hourly saving again, and open the site.
7. Deletions made after the newest copy are lost with it. If there may be any, say so publicly.
8. The ledger misses the AI calls made since the backup: until the month ends, compare it with
   the providers' own bills.

## Monitoring

- [ ] An uptime check from outside the server for the website, the API and sign-in.
- [ ] Alerts for low disk, high memory, failed backups, and expiring certificates.
- [x] The app warns once per period at 50%, 80% and 100% of the site's AI budget: a log line, and an event in error
      reporting where `SENTRY_DSN` is set.
- [ ] Error reporting tells the owner about each new issue, so that these warnings reach them.
- [ ] Error reports and logs hold no emails, goals, evidence, tokens or keys.

## Load test with Grafana k6

Must pass before going live, and again after any large change to the API, database or server.

**Setup**

- Run the final configuration on the real server size, using invented accounts and data.
- Run k6 from another machine: on the same server it would compete for the same CPU.
- If the server is shared, pick a quiet hour and watch the other product.
- Never call paid services. Set `AI_OUTAGE=true` **and** leave the Tavily key empty: the outage
  switch does not stop Tavily searches. Test slow AI separately with a fake model.
- Don't load-test GitHub, Google or the email service. Use test accounts with email and password.

**Scenarios** *(estimates, until real traffic is known)*

| Scenario | Load | Purpose |
| --- | --- | --- |
| Smoke | 1 user, 1 minute | The script and all five capabilities work |
| Normal | 50 users at once, 10 minutes | Expected launch traffic |
| Spike | 0 to 200 users in 30 seconds, held for 2 minutes | A launch post gets shared |
| Endurance | 25 users, 2 hours | Memory leaks, connections running out |
| Breaking point | Add users until a limit fails | Know the real ceiling |

Each user signs in, opens their profile, edits a skill, reads the gap, opens a path and completes a
step. A share of the traffic goes through MCP.

**Pass marks** for the normal scenario, written as k6 thresholds so a failure stops the release:

- [ ] Fewer than 1% of requests fail (`http_req_failed: rate<0.01`).
- [ ] 95% of requests finish within 500 ms and 99% within 1.5 s (`http_req_duration`).
- [ ] More than 99% of checks pass (`checks: rate>0.99`).
- [ ] No container restarts; memory stays under 80% of its limit.
- [ ] No developer ever receives another developer's data.
- [ ] The other product on the server stays within its normal response times.

For the spike, slower answers and "too many requests" replies are fine; crashes, lost data and
manual recovery are not.

## Go-live gate

- [ ] What "Your account" promises about deletions is true, and only the operator can make it so: backups
      expire within 30 days, Logto's audit log is cleaned every day, the deletion records are saved outside
      the server and those copies expire after 7 days. Each has run and was checked, not only set up.
- [ ] Every box above is ticked, or its exception is written in the decision log.
- [ ] Security review done, with no serious finding open.
- [ ] The two GitHub address checks under "Sign-in" passed, or GitHub sign-in is left out.
- [ ] Privacy notice and terms published.
- [ ] Written permission to use `skills.json` in a public product, or our own skill list in its place.
- [ ] Any hackathon terms accepted at registration checked for public hosting.
- [ ] Rolling back to the previous version has been tried.
