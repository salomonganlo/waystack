---
name: llm-provider
description: Add or change an LLM provider (Ollama, OpenAI, Anthropic, Google Gemini, OpenRouter, others) in the app's provider factory with the required failure handling and tests. Use when touching app/llm/ or provider configuration.
---

# Add an LLM provider

1. Look up the current LangChain integration with context7 (`find-docs`): package name, `init_chat_model` provider string, constructor args (model, base_url, timeout, max_retries).
2. `uv add <integration package>`.
3. Settings: add the provider name to the allowed values and any env var names to `app/config.py` (typed, `SecretStr` for keys) and to `.env.example` with an empty value. Never put a real key anywhere; ask the user to set it.
4. Factory (`app/llm/factory.py`): one branch or mapping entry; always pass the timeout and turn the client's own retries off (`ChatModels` retries, so that `metered` sees each attempt); name its output-limit field in `app/llm/output_limits.py` and its default model's price, with source and date, in `app/llm/prices.py`; include it in `.with_fallbacks()` from `LLM_FALLBACKS`.
5. Tests first (fake model, no network): provider selected from settings; timeout, 500 and bad key fall through to the next provider and finally to the deterministic result with `ai_available=False`.
6. Update the README keys table ("Run it locally" → the `LLM_PROVIDER` row) with the new key name.
