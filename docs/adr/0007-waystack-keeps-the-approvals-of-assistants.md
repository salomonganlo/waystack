# Waystack itself keeps which assistants a developer approved

A removed assistant must be refused on its next call (#303), but Logto cannot take back its access token, and its refresh token brings new ones for months. So Waystack keeps a row for each **approval** (one time the developer let the assistant in; Logto's grant) and checks it at every call. OAuth has no claim for it: a small script in Logto adds the grant's ID and type to each token. Removing an assistant ends all its approvals; connecting it again makes a new one.

## Considered options

- **Only tell Logto to end the grant:** issued tokens would work until they expire, and a removal would fail while Logto is down.
- **Accept tokens made after the removal:** no script, but the first refresh would let the assistant back in.
- **"Allow again" on the website:** no script, but connecting the assistant again would not be enough.
- **Ask Logto at each call:** every call would wait for Logto and fail with it.

## Consequences

- Without the script, no assistant can connect.
- After a removal, an approval that Waystack has not seen counts as new only if its first call brings a first token, made since. A refreshed one could come from before the removal, so it is refused for good. The cost: a new approval whose very first call already has a refreshed token must be given once more.
- An approval given just before the removal, whose first token is made just after it, still counts as new.
- The website also asks Logto, once, to end the grants. Only the case just above depends on the answer.
- An application registered by hand in Logto can get its old grant again, and then stays refused. So assistants connect by the address of their description only.
- The name shown is the site of that address, not what the assistant calls itself.
- Ended approvals stay until the account is deleted.
