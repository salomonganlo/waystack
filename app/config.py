"""Typed settings read from the environment (and the gitignored env file)."""

from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.domain.budget import DECIDED, Budget
from app.domain.limits import (
    DEFAULT_MAX_ENRICHMENT_ATTEMPTS,
    DEFAULT_MAX_PATH_STEPS,
    Limits,
)
from app.llm.deadline import DEFAULT_DEADLINE_SECONDS

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TAVILY_API = "https://api.tavily.com"


class AppMode(StrEnum):
    """`local`: one person's clone, with the profile picker. `hosted`: the public site."""

    LOCAL = "local"
    HOSTED = "hosted"


type LLMProvider = Literal["anthropic", "openai", "google_genai", "ollama", "openrouter"]


PROVIDER_LABELS: dict[LLMProvider, str] = {
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google_genai": "Google Gemini",
    "ollama": "Ollama",
    "openrouter": "OpenRouter",
}


class ModelChoice(BaseModel):
    """One chat model of the provider chain: a provider and its model name."""

    model_config = ConfigDict(frozen=True)

    provider: LLMProvider
    model: str = Field(min_length=1)

    @property
    def name(self) -> str:
        """The `provider:model` form: how a choice is stored, posted and configured."""
        return f"{self.provider}:{self.model}"

    @property
    def label(self) -> str:
        """The choice as the developer reads it: "Anthropic · claude-haiku-5-5"."""
        return f"{PROVIDER_LABELS[self.provider]} · {self.model}"


def _parse_fallbacks(raw: object) -> object:
    """`"ollama:llama3.1, openai:gpt-x"` → model choices, in order; anything else as is."""
    if not isinstance(raw, str):
        return raw
    choices: list[dict[str, str]] = []
    pairs = filter(None, (part.strip() for part in raw.split(",")))
    for number, pair in enumerate(pairs, start=1):
        provider, separator, model = pair.partition(":")
        if not separator:
            # Its place only: a key may have been pasted here by mistake.
            raise ValueError(f"LLM_FALLBACKS entry {number} is not provider:model")
        choices.append({"provider": provider.strip(), "model": model.strip()})
    return choices


def _parse_names(raw: object) -> object:
    """`"a.example.com, b.example.com"` → the names, in order; anything else as is."""
    if not isinstance(raw, str):
        return raw
    return tuple(filter(None, (part.strip() for part in raw.split(","))))


class Settings(BaseSettings):
    # `hide_input_in_errors`: else a failed cross-field check quotes the values, keys included.
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_ignore_empty=True, hide_input_in_errors=True
    )

    # What each mode refuses to start with is in `app/hosting.py`.
    app_mode: AppMode = AppMode.LOCAL
    # Hosted mode only: the names the site answers to. Local mode has its own fixed ones.
    allowed_hosts: Annotated[tuple[str, ...], NoDecode, BeforeValidator(_parse_names)] = ()
    # Hosted mode only: the website's one address, where the sign-in service sends people back.
    public_url: str | None = None
    # Hosted mode only: the sign-in service (Logto, ADR 0002) and Waystack's registration there.
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    # Hosted mode only: the address assistants connect to (`app/mcp/hosted.py`), which their
    # tokens must be issued for.
    mcp_public_url: str | None = None
    # Hosted mode only: Waystack's machine-to-machine application there, used for nothing but
    # deleting someone who deletes their account (#262).
    logto_management_app_id: str | None = None
    logto_management_app_secret: SecretStr | None = None

    # The developer's own database (D34), on the local server of `make db`; agents set another.
    # The password opens nothing but that server (compose.postgres.yaml). An address can hold a
    # real one: kept out of the repr.
    database_url: str = Field(
        default="postgresql+psycopg://waystack_developer:local-developer@127.0.0.1:54329/waystack_dev",
        repr=False,
    )
    # How long a write waits for another one to finish before it fails.
    database_busy_timeout_seconds: float = Field(default=15.0, gt=0)
    skill_graph_path: Path = PROJECT_ROOT / "skills.json"
    goal_templates_path: Path = PROJECT_ROOT / "app" / "data" / "goal_templates.json"
    # Signs the session cookie. When unset, a random key is made at startup,
    # so sessions last only until the server restarts.
    session_secret: SecretStr | None = None
    # Marks the session cookie Secure (sent over HTTPS only). Off by default: the app is
    # local-only and served over plain HTTP on 127.0.0.1.
    session_https_only: bool = False

    # Import from GitHub reads public data and needs no token. An optional token only
    # raises the API rate limit; it is sent only to https://api.github.com, whatever
    # `github_api_url` says, and never stored.
    github_token: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_raw_url: str = "https://raw.githubusercontent.com"
    github_timeout_seconds: float = Field(default=10.0, gt=0)
    # Hosted mode only: the most imports of one developer in an hour. One import makes up to 91
    # API requests (the list, then 3 for each of 30 repositories); with a token GitHub allows the
    # whole site 5,000 an hour.
    github_imports_per_hour: int = Field(default=5, ge=1)

    # The chat model, then its fallbacks in order. A provider whose key is unset is
    # left out; with none left, every AI call takes its fixed fallback.
    llm_provider: LLMProvider = "anthropic"
    llm_model: str = Field(default="claude-haiku-5-5", min_length=1)
    llm_fallbacks: Annotated[
        tuple[ModelChoice, ...], NoDecode, BeforeValidator(_parse_fallbacks)
    ] = ()
    llm_timeout_seconds: float = Field(default=4.0, gt=0)
    llm_max_retries: int = Field(default=2, ge=0, le=2)
    # Only for a model that can write less than the app asks for (up to 12,288 tokens, its
    # thinking included) and answers 400: the most it can write.
    llm_max_output_tokens: int | None = Field(default=None, ge=1)
    # The most one AI-backed request waits for all its AI calls together (model and
    # Tavily, retries and fallback models included), whatever the per-call timeouts add up to.
    llm_deadline_seconds: float = Field(default=DEFAULT_DEADLINE_SECONDS, gt=0, le=120)
    # Demo and test switch: it turns the LLM off, so every LLM call fails at once and the
    # fallbacks show. Tavily searches (market posts, step resources) still run; the
    # linked-page read is skipped, as it only feeds the AI review.
    ai_outage: bool = False

    # What one roadmap can make the app pay for (#223): gap changes cannot grow a path past
    # this many steps, and a path version is enriched at most this many times.
    max_path_steps: int = Field(default=DEFAULT_MAX_PATH_STEPS, ge=1)
    max_enrichment_attempts: int = Field(default=DEFAULT_MAX_ENRICHMENT_ATTEMPTS, ge=1)

    # The most to spend on paid AI and search calls, in US dollars (ADR 0005): the site budget
    # for everyone together, and one developer's AI allowance. Unset: no limit in local mode,
    # and the decided amounts in hosted mode.
    site_budget_year_usd: Decimal | None = Field(default=None, gt=0)
    site_budget_month_usd: Decimal | None = Field(default=None, gt=0)
    site_budget_day_usd: Decimal | None = Field(default=None, gt=0)
    ai_allowance_month_usd: Decimal | None = Field(default=None, gt=0)
    ai_allowance_day_usd: Decimal | None = Field(default=None, gt=0)

    anthropic_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    google_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434"

    # Tavily Extract reads the public link of a step's evidence, and Tavily Search finds
    # resources for new steps. Without a key, links are not read (the review uses the
    # evidence text alone) and steps keep their fallback doc links.
    tavily_api_key: SecretStr | None = None
    # Where the calls go. Only Tavily itself gets the key: the browser tests give an address of
    # this machine.
    tavily_api_url: Annotated[str, AfterValidator(lambda url: url.rstrip("/"))] = TAVILY_API
    tavily_timeout_seconds: float = Field(default=5.0, gt=0)
    # Job posts below this Tavily relevance score are not market data (D30).
    market_min_score: float = Field(default=0.5, ge=0, le=1)

    # Optional LangSmith tracing: on only with both the switch and a key.
    langsmith_tracing: bool = False
    langsmith_api_key: SecretStr | None = None
    langsmith_project: str = "waystack"

    # Optional Sentry error reporting: on only when the DSN is set; the DSN is the one switch.
    sentry_dsn: SecretStr | None = None
    sentry_environment: str = "development"
    sentry_release: str | None = None
    sentry_traces_sample_rate: float = Field(default=0.0, ge=0, le=1)

    @property
    def limits(self) -> Limits:
        """The limits of one roadmap. A claimed enrichment holds its version for longer than
        its AI calls can last, so a claim that expires belongs to a request that died."""
        return Limits(
            path_steps=self.max_path_steps,
            enrichment_attempts=self.max_enrichment_attempts,
            enrichment_lease=timedelta(seconds=self.llm_deadline_seconds + 30),
        )

    @property
    def budget(self) -> Budget:
        """The limits on spending: the ones set, and in hosted mode the decided ones."""
        unset = DECIDED if self.app_mode is AppMode.HOSTED else Budget()
        return Budget(
            site_year=self.site_budget_year_usd or unset.site_year,
            site_month=self.site_budget_month_usd or unset.site_month,
            site_day=self.site_budget_day_usd or unset.site_day,
            developer_month=self.ai_allowance_month_usd or unset.developer_month,
            developer_day=self.ai_allowance_day_usd or unset.developer_day,
        )

    @property
    def model_choices(self) -> tuple[ModelChoice, ...]:
        """The configured chat models, the main one first, whether or not they have a key."""
        return (ModelChoice(provider=self.llm_provider, model=self.llm_model), *self.llm_fallbacks)

    @model_validator(mode="after")
    def _per_call_timeouts_fit_the_deadline(self) -> Self:
        """The calls of one model, retries included, and a Tavily call must each end before
        the overall deadline; otherwise the first slow call uses the whole budget and a
        fallback model never gets a turn (a timeout is retried)."""
        tries = self.llm_max_retries + 1
        if tries * self.llm_timeout_seconds >= self.llm_deadline_seconds:
            raise ValueError(
                "(LLM_MAX_RETRIES + 1) x LLM_TIMEOUT_SECONDS must be shorter than"
                " LLM_DEADLINE_SECONDS"
            )
        if self.tavily_timeout_seconds >= self.llm_deadline_seconds:
            raise ValueError("TAVILY_TIMEOUT_SECONDS must be shorter than LLM_DEADLINE_SECONDS")
        return self
