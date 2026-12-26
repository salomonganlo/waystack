"""The MCP server (#302, ADR 0003): Waystack from an assistant the developer already has.

- `python -m app.mcp` serves one local profile over stdio, on the developer's own machine;
- `uvicorn --factory app.mcp.hosted:serve` is the hosted process, which takes access tokens.

Both offer the tools of `app.mcp.tools`. Neither builds a chat model or a search, whatever keys
its environment holds, so an assistant never spends the AI and search budget (ADR 0005).
"""
