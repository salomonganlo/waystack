---
paths:
  - "app/agent/**"
  - "app/llm/**"
  - "tests/**/*llm*"
  - "tests/**/*agent*"
---

# Agent feature and LLM providers (scored: "how well your agent feature works, including when an LLM call fails")

- One entry point: `app/llm/factory.py` builds chat models with `langchain.chat_models.init_chat_model` from settings: `LLM_PROVIDER` (ollama | openai | anthropic | google_genai | openrouter), `LLM_MODEL`, `LLM_FALLBACKS`, `LLM_TIMEOUT_SECONDS`. OpenRouter goes through the OpenAI-compatible client with its base URL.
- Every model call has a timeout and bounded retries; every AI call goes through `ChatModels.ask` (D21), which walks the models in order and owns the outage check, failure reason, logging and trace outcome: nodes pass prompt, `validate` and `fallback` only.
- **Deterministic core first**: gap analysis and the learning path are computed without the LLM. The LLM personalises, explains and reorders; it is never the only source of a core capability.
- When every provider fails: return the deterministic result, flag `ai_available=False`, show a visible notice in the UI, and log the error class (not the prompt, not keys).
- Validate LLM output with structured output / Pydantic; on malformed output fall back as above.
- LangGraph: typed state (`TypedDict`/Pydantic), small nodes, explicit edges; keep graph construction in `app/agent/graph.py`.
- LangSmith is optional (`LANGSMITH_TRACING`); off in tests; never send keys or personal data in traces (`hide_inputs` for sensitive nodes).
- API keys come only from env; a key typed in the UI lives in memory for the request/session only — never in SQLite, cookies or logs.
- Required tests (fake chat model, no network): timeout, HTTP 500, invalid key, malformed output, all providers down → app still serves gap + path with the fallback flag.
- Check current LangChain/LangGraph APIs with context7 before writing code.
