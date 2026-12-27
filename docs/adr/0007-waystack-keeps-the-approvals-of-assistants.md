# Waystack itself keeps which assistants a developer approved

A developer can remove an assistant's access, and it must be refused on its next call (#303). Its access token stays valid for up to an hour and Logto cannot take it back; its refresh token brings new ones for months. So Waystack keeps a row for each **approval** (one time the developer let the assistant in) and checks it at every call. Logto calls an approval a grant. OAuth has no claim for it, so a two-line script in Logto adds the grant's ID to each access token as `waystack_grant`. Removing an assistant marks all its approvals as removed; connecting it again makes a new grant, which works at once, while every token of an old grant stays refused, refreshed ones too.

## Considered options

- **Tell Logto to end the grant, and nothing else:** no table, but issued tokens would work until they expire, and a removal would fail while Logto is down.
- **Remember per assistant when it was removed, and accept tokens made later:** no script in Logto, but the first refresh after the removal would let the assistant back in.
- **The same, and "Allow again" on the website:** safe without the script, but connecting the assistant again would not be enough, and nothing the assistant shows could say so.
- **`auth_time` of the token:** it is the time of the sign-in, not of the approval, and a new approval in a signed-in browser keeps the old one.
- **Ask Logto at each call:** always right, but each call would wait for Logto and fail with it.

## Consequences

- A token without a client or a grant is refused (401) and logged as an error: without the script, no assistant can connect. That is better than a removal that silently does nothing.
- A removed assistant gets a 401, not a tool's error, so that it asks the person to connect it again.
- Waystack hears of an approval at its first call. One from before a removal that is first seen after it is refused if its token was made before the removal, and from then on. Only an approval that was never used before the removal, and whose first call comes with a token refreshed after it, would pass for a new one. Ending the grants at Logto closes that gap, when Logto answers.
- After a removal the website asks Logto once, in the background, to end that client's grants given up to then. A failure is only logged. It needs `read:users` and `update:users` of the Management API, or `all` on 1.47.0.
- Logto gives assistants that identify themselves by an address (client ID metadata documents) a new grant at each approval. An application registered by hand can get its old grant again in the same browser session, and would then stay refused until Logto has ended that grant. So assistants connect by address only.
- The name shown is the site in the client's ID, which Logto has fetched the description from, not the name an assistant gives itself. Two assistants of one site have the same name; the API gives the full ID too.
- The last use is written at most once an hour per approval; other calls only read. Removed approvals stay until the account is deleted, and are in the data download.
- Leaving Logto needs the same claim from its successor.
