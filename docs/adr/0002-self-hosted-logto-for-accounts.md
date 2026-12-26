---
status: accepted, pending the sign-in trial
---

# Real accounts through a self-hosted Logto

On a public address, the profile picker (D3) would let anyone open any profile. Developers will sign in with GitHub, Google, or email and password, through a Logto instance we host. Logto handles passwords, account recovery and the OAuth that MCP clients need, and hosting it keeps account data under our control at no licence cost.

This reverses the "no sign-in" part of D3.

## Considered options

- **Anonymous trial profiles:** faster to launch, but a path followed for weeks would be lost with a cookie.
- **Logto Cloud, Clerk, Auth0, WorkOS, Supabase, Stytch:** less to operate, but each fell short on price, EU storage, export of password hashes, or maturity of MCP support.
- **Sign-in built into FastAPI:** no extra service, but we would own password security and an OAuth server.

## Trial results so far

The local half of the trial (`trials/logto/`, Logto 1.47.0 with its own Postgres 18) passed all 14 checks on 2026-12-25:

- Email and password sign-up and sign-in, and refresh, work.
- Tokens for another API, and unsigned, altered or expired ones, are refused.
- Valid tokens keep working while Logto is stopped.
- Password hashes can be exported, so we can leave Logto. A backup restored into an empty database lets the same person sign in. The backup must include Logto's database roles.
- Logto used 243 MiB idle and 427 MiB under light load; its Postgres used 49 and 66 MiB.

Still open, on a public address: GitHub, Google, real email, and Claude and ChatGPT staying connected. Two risks: ChatGPT may ask for scopes that Logto refuses, and staying connected relies on a Logto setting marked experimental.

## Consequences

- We take on Logto's updates, backups and monitoring.
- Waystack gives each developer its own ID and links the Logto ID to it, so Logto can be replaced.
- If the trial with Claude and ChatGPT fails on the self-hosted version, this decision is reopened before accounts are built.
