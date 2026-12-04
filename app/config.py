"""Typed settings read from the environment (and the gitignored env file)."""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str = f"sqlite:///{PROJECT_ROOT / 'waystack.db'}"
    skill_graph_path: Path = PROJECT_ROOT / "skills.json"
    goal_templates_path: Path = PROJECT_ROOT / "app" / "data" / "goal_templates.json"
    # Signs the session cookie. When unset, a random key is made at startup,
    # so sessions last only until the server restarts.
    session_secret: SecretStr | None = None

    # Import from GitHub reads public data and needs no token. An optional token only
    # raises the API rate limit; it is sent to the API host only and never stored.
    github_token: SecretStr | None = None
    github_api_url: str = "https://api.github.com"
    github_raw_url: str = "https://raw.githubusercontent.com"
    github_timeout_seconds: float = Field(default=10.0, gt=0)
