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

## Consequences

- We take on Logto's updates, backups and monitoring.
- Waystack gives each developer its own ID and links the Logto ID to it, so Logto can be replaced.
- If the trial with Claude and ChatGPT fails on the self-hosted version, this decision is reopened before accounts are built.
