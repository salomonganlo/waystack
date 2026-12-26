"""`make check-env`: load `Settings` exactly as the app does and report what is wrong.

Only variable names are printed, never values: a secret must not reach a terminal or a log.
"""

import sys
from pathlib import Path

from pydantic import ValidationError

from app.config import LLMProvider, Settings
from app.hosting import startup_problems
from app.llm.factory import provider_has_credentials

KEY_VARIABLES: dict[LLMProvider, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "google_genai": "GOOGLE_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "ollama": "OLLAMA_BASE_URL",
}


def _problems(error: ValidationError) -> list[str]:
    """One line per invalid variable. Pydantic's messages never quote the value."""
    return [
        f"{'.'.join(map(str, problem['loc'])).upper()}: {problem['msg']}"
        if problem["loc"]
        else str(problem["msg"])
        for problem in error.errors()
    ]


def _chosen_provider_lacks_its_key(settings: Settings) -> str | None:
    # The default provider without a key is the normal fresh clone (fallback mode); only a
    # provider the developer chose on purpose is an error.
    if "llm_provider" not in settings.model_fields_set:
        return None
    if provider_has_credentials(settings, settings.llm_provider):
        return None
    return f"LLM_PROVIDER={settings.llm_provider} needs {KEY_VARIABLES[settings.llm_provider]}"


def _warnings(settings: Settings) -> list[str]:
    """What is missing but not fatal: the app runs, with fixed fallbacks instead of AI."""
    warnings: list[str] = []
    if not Path(str(Settings.model_config.get("env_file"))).exists():
        warnings.append("no .env file: using defaults and the shell environment")
    chain: list[LLMProvider] = [settings.llm_provider]
    chain.extend(choice.provider for choice in settings.llm_fallbacks)
    keyless: list[LLMProvider] = [p for p in chain if not provider_has_credentials(settings, p)]
    if len(keyless) == len(chain):
        warnings.append(
            f"{KEY_VARIABLES[settings.llm_provider]} is not set: no LLM, so every AI call uses"
            " its fixed fallback (fallback mode)"
        )
    else:
        warnings.extend(f"{KEY_VARIABLES[p]} is not set: {p} is skipped" for p in keyless)
    if settings.tavily_api_key is None:
        warnings.append("TAVILY_API_KEY is not set: links are not read, steps keep doc links")
    return warnings


def main() -> int:
    try:
        settings = Settings()
    except ValidationError as error:
        print(*_problems(error), sep="\n", file=sys.stderr)
        return 1
    if problems := startup_problems(settings):
        print(*problems, sep="\n", file=sys.stderr)
        return 1
    if problem := _chosen_provider_lacks_its_key(settings):
        print(problem, file=sys.stderr)
        return 1
    for warning in _warnings(settings):
        print(f"warning: {warning}")
    print("environment OK")
    return 0
