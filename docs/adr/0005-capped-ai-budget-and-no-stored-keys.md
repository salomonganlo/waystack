# A capped AI budget, and no stored user keys

AI and Tavily on the hosted site together may cost at most 100 (USD or EUR) a year. Only signed-in developers with a verified email can use AI, each with an allowance, and the site stops calling paid services when its budget is reached. The fixed fallbacks (D6, D7) then answer, so Waystack keeps working.

## Considered options

- **Let people store their own API key on the hosted site:** unlimited AI for them, but a leak would cost them money.
- **Own API key only:** almost no cost to us, but most visitors would never see the AI features.

## Consequences

- On busy days many people will see the fallback, with a notice that says why.
- Heavier use goes through MCP, where the person's own assistant does the reasoning.
- People who clone the project put their own key in their local environment file; the hosted limits do not apply there.
