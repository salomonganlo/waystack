# Sign-in trial: self-hosted Logto

A throwaway trial for issue #257. It confirms or reopens ADR 0002 (`docs/adr/`) before Waystack builds
real accounts on Logto. Nothing here is part of the app: it has its own dependencies, containers,
volumes and settings.

| File | What it is |
| --- | --- |
| `compose.yaml` | Logto 1.47.0 and its own Postgres 18, reachable from this machine only |
| `mcp_server.py`, `token_check.py` | A test MCP server with one tool, `whoami`, and its token rules |
| `trial.py` | The command used below; `stack.py` and `logto_client.py` do its work |
| `tests/` | Token rules and MCP answers, tested without Logto or Docker |
| `.local/` | Generated secrets and backups. Not in git. Never open, share or paste them |

**Secrets:** `trial.py` generates them and never prints them. You type provider secrets only into
Logto's console or the hidden prompt of `trial.py credentials`. Never paste one into a chat, an issue
or a commit.

Run every command from this folder. You need Docker with Compose and `uv`. The sign-up check in part 1 needs
Docker Desktop: Logto sends its code to a mail catcher on this machine, which Docker on Linux cannot reach.

## Part 1: on this machine

1. **Test the token rules** (no Docker): `uv run pytest`
2. **Download the images.** Compose is set never to download, so this is a deliberate step, about
   177 MB for Logto:

   ```sh
   docker pull ghcr.io/logto-io/logto:1.47.0
   docker pull postgres:18-alpine
   ```

3. **Start:** `uv run trial.py init`, then `uv run trial.py up`. The first start fills the database
   and can take a minute or two.
4. **Create the admin account** (*owner*): open <http://localhost:23002> and sign up. It exists only in
   this trial.
5. **Give the script access** (*owner*): in the console, **Applications > Create application >
   Machine-to-machine**, and assign it the role **Logto Management API access**. Then run
   `uv run trial.py credentials` and enter the app's ID and secret.
6. **Configure Logto:** `uv run trial.py setup`. It creates the API, its `mcp:whoami` permission, a
   default role for new users, dynamic apps with refresh tokens, email and password sign-in, and the
   client the checks use.
7. **Check:** `uv run trial.py check`. It takes several minutes: it stops and starts Logto, restores a
   backup and measures memory. Copy the PASS and FAIL lines into the results table.

**Optional: Claude Code, before anything is public.** It supports dynamic apps and signs in through
an address on this machine. Create a user with an email and password in **User management**, give it the
**Trial user** role if it has none, and run `uv run trial.py serve`. In a second terminal:

```sh
claude mcp add --transport http waystack-trial http://localhost:23003/mcp
claude mcp login waystack-trial
```

Then ask Claude Code to call `whoami`. Remove it with `claude mcp remove waystack-trial`.

## Part 2: on a public address

Only the owner can do the steps marked *owner*: they need the domain, the server or a personal
account. Part 2 starts from an empty trial, because the public address becomes part of every token.

| Address | Serves | Behind the proxy |
| --- | --- | --- |
| `https://waystack.trustgoms.com` | The website: only named in the provider forms for now | Nothing yet |
| `https://api.waystack.trustgoms.com/mcp` | The test MCP server | `127.0.0.1:23003` |
| `https://auth.waystack.trustgoms.com` | Sign-in | `127.0.0.1:23001` |

Port 23002, the admin console, is never proxied.

### Server

1. **DNS** (*owner*): point `api.waystack` and `auth.waystack` at the server (an A record, and AAAA if it
   has IPv6). Wait until `dig +short auth.waystack.trustgoms.com` answers.
2. **Reverse proxy** (*owner*): HTTPS with automatic certificates. With Caddy:

   ```caddyfile
   api.waystack.trustgoms.com {
       reverse_proxy 127.0.0.1:23003
   }
   auth.waystack.trustgoms.com {
       # Some MCP clients look here first; Logto serves the same document one level down.
       rewrite /.well-known/oauth-authorization-server/oidc /oidc/.well-known/oauth-authorization-server
       reverse_proxy 127.0.0.1:23001
   }
   ```

   Caddy sets the forwarded headers itself. Another proxy must pass on `Host` and set
   `X-Forwarded-Proto`, `X-Forwarded-Host` and `X-Forwarded-For`; Logto's
   [deployment guide](https://docs.logto.io/logto-oss/deployment-and-configuration#reverse-proxy) has an
   Nginx example. If the proxy runs in a container, `127.0.0.1` is the container itself: use host
   networking or a shared Docker network.
3. **Start** (*owner*, on the server): clone the repository, pull the two images as in part 1, then:

   ```sh
   uv run trial.py init --public
   uv run trial.py up
   ```

4. **Open the console** (*owner*) through a tunnel, then create the admin account at
   <http://localhost:23002>:

   ```sh
   ssh -L 23002:127.0.0.1:23002 <your server>
   ```

5. **Give the script access** (*owner*): as in part 1, step 5, on the server.

### Email

6. **Email delivery** (*owner*): choose an email service and set up SPF, DKIM and DMARC as it says. In the
   console, **Connectors > Email and SMS connectors**, add **SMTP** or your service, and send a test.
7. **Configure Logto:** `uv run trial.py setup`. If it says there is no email connector, finish step 6
   and run it again.
8. **Start the MCP server:** `uv run trial.py serve`, in a terminal that stays open.
9. **Check the addresses:** in another terminal, `uv run trial.py check --public`.

### GitHub and Google

For both: in the console, **Connectors > Social connectors**, add the connector and copy its **Callback
URI**. Do not type it by hand: it ends with an ID Logto creates. It looks like
`https://auth.waystack.trustgoms.com/callback/<connector ID>`.

10. **GitHub** (*owner*): **Settings > Developer settings > OAuth apps > New OAuth App**. Homepage
    `https://waystack.trustgoms.com`, authorization callback URL as copied, device flow off. Generate a
    client secret and put the ID and secret in Logto's connector form.
11. **Google** (*owner*): in the Google Cloud console, create a project and fill in the consent screen:
    audience **External**, and your own account as a test user. Then **Credentials > Create credentials >
    OAuth client ID > Web application**, with origin `https://auth.waystack.trustgoms.com` and the
    copied redirect URI. Put the ID and secret in Logto's connector form.
12. **Show both buttons:** **Sign-in & account > Sign-up and sign-in**, add GitHub and Google under social
    sign-in.
13. **Try all three ways to sign in**, each in a private window, while connecting Claude below.

### Claude and ChatGPT

`setup` has already switched on dynamic apps and refresh tokens. To see them: **Applications >
Third-party apps > Dynamic app**. Its **Permissions** tab must list `mcp:whoami`.

14. **Shorten the token** so a refresh happens while you watch: **API resources > Trial MCP server**, set
    the token lifetime to 300 seconds.
15. **Claude** (*owner*): **Customize > Connectors > Add > Add custom connector**, URL
    `https://api.waystack.trustgoms.com/mcp`. Keep **OAuth** and **Claude's OAuth client (CIMD)**.
    Connect, sign in, and ask Claude to call `whoami`.
16. **ChatGPT** (*owner*, on the web): **Plugins > + > Add custom MCP server**, the same URL, **OAuth**.
    Sign in and ask it to call `whoami`. Your plan or workspace may limit who can add one.
17. **Refresh:** ask both again after 10 minutes, and again the next day. Neither may ask for a new
    sign-in.
18. **Second account:** repeat with another account. `whoami` must return a different ID.

If a client fails:

| What you see | Likely cause |
| --- | --- |
| `invalid_scope` | The client asked for a user permission the dynamic app does not grant. Read `scope=` in the browser's address, and grant only what is needed in **Permissions** |
| Connected, but `whoami` answers 403 | The user has no role with `mcp:whoami`. Default roles apply only to users created after `setup` |
| Works, then asks to sign in again | No refresh token. Check that `scope=` held `offline_access` |
| 421 from the MCP server | The proxy changed the `Host` header |
| Logto's addresses start with `http://` | The proxy does not send `X-Forwarded-Proto` |

## Results

Write the outcome in ADR 0002. Leave out emails, user IDs and server details.

| Criterion | How | Result | Date |
| --- | --- | --- | --- |
| Token rules, wrong issuer included | `check` | Pass | 2026-12-25 |
| Metadata has what Claude and ChatGPT need | `check`, `check --public` | Pass on this machine; public address still to check | 2026-12-25 |
| Call without a token is sent to sign-in | `check`, `check --public` | Pass on this machine; public address still to check | 2026-12-25 |
| Email and password sign-up and sign-in | `check` | Pass | 2026-12-25 |
| Right token accepted | `check` | Pass | 2026-12-25 |
| Other API's, unsigned, tampered and expired tokens refused | `check` | Pass | 2026-12-25 |
| Refresh works | `check` | Pass | 2026-12-25 |
| Password hashes can be exported | `check` | Pass | 2026-12-25 |
| Valid tokens work while Logto is stopped | `check` | Pass | 2026-12-25 |
| Backup, restore, same sign-in, on the same machine | `check` | Pass | 2026-12-25 |
| The same restore on a second, clean machine | By hand | | |
| Memory: Logto idle / loaded | `check` | 243 / 427 MiB | 2026-12-25 |
| Memory: Postgres idle / loaded | `check` | 49 / 66 MiB | 2026-12-25 |
| Real email arrives, not in spam | By hand | | |
| GitHub sign-in | By hand | | |
| Google sign-in | By hand | | |
| Claude connects; still connected after a refresh, and the next day | By hand | | |
| ChatGPT connects; still connected after a refresh, and the next day | By hand | | |
| A second account gets its own ID | By hand | | |

**Restore on a clean machine, by hand:** `uv run trial.py backup` writes `.local/backup/`. It holds
password hashes and signing keys: copy it over an encrypted connection only, and delete it afterwards. It
needs both files: `roles.sql` first, then `logto.dump`. `restore_to_empty_database` in `stack.py` shows the
two commands.

## Remove the trial

`uv run trial.py down` removes this trial's containers, network, two volumes, settings and backups. It
touches nothing else: every name starts with `waystack-logto-trial`. The images stay; remove Logto's with
`docker image rm ghcr.io/logto-io/logto:1.47.0`.

After part 2, the owner also removes the connectors in Claude and ChatGPT, the GitHub and Google app
registrations, the email service's key, the two proxy entries and the DNS records.
