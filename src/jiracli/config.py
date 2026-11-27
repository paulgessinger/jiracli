"""Typed configuration for jiracli.

Non-secret settings (Jira URL, poll interval) live in a validated ``config.toml``
loaded through pydantic-settings. The Personal Access Token is a secret and is
*not* stored in that file: it is read from the OS keyring, falling back to the
``JIRA_PAT`` environment variable.
"""

from __future__ import annotations

import tomllib
from typing import Type

import keyring
import tomli_w
from keyring.errors import KeyringError
from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from jiracli.paths import config_file
from jiracli.theming import AUTO, validate_theme

KEYRING_SERVICE = "jiracli"
KEYRING_USERNAME = "pat"
PAT_ENV_VAR = "JIRA_PAT"

DEFAULT_URL = "https://its.cern.ch/jira"


class Settings(BaseSettings):
    """Validated jiracli settings, sourced from ``config.toml`` + environment.

    Environment variables (prefix ``JIRACLI_``, e.g. ``JIRACLI_POLL_SECONDS``)
    override values from the TOML file.
    """

    model_config = SettingsConfigDict(
        env_prefix="JIRACLI_",
        extra="ignore",
    )

    url: str = Field(default=DEFAULT_URL, description="Base URL of the Jira instance")
    poll_seconds: int = Field(
        default=60, ge=10, description="Background poll interval in seconds"
    )
    notifications: bool = Field(
        default=True,
        description="Send desktop notifications when watched issues gain activity",
    )
    theme: str = Field(
        default=AUTO,
        description="Theme name, or 'auto' to follow the terminal background",
    )

    @field_validator("url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("theme")
    @classmethod
    def _known_theme(cls, value: str) -> str:
        return validate_theme(value)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: Type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Precedence: explicit init args > environment > config.toml.
        return (
            init_settings,
            env_settings,
            TomlConfigSettingsSource(settings_cls, toml_file=config_file()),
        )


def load_settings() -> Settings:
    """Load and validate settings. Raises on malformed config."""
    return Settings()


def save_settings(
    url: str,
    poll_seconds: int,
    notifications: bool = True,
    theme: str | None = None,
) -> None:
    """Write the non-secret settings to ``config.toml`` and re-validate.

    ``theme`` is left untouched when ``None``.
    """
    values: dict[str, object] = {
        "url": url.rstrip("/"),
        "poll_seconds": poll_seconds,
        "notifications": notifications,
    }
    if theme is not None:
        values["theme"] = theme
    update_settings(**values)


def save_theme(theme: str) -> None:
    """Persist the active theme, so an in-app theme change survives a restart."""
    update_settings(theme=theme)


def update_settings(**values: object) -> None:
    """Merge ``values`` into ``config.toml``, keeping any other keys."""
    path = config_file()
    data: dict[str, object] = {}
    if path.exists():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    data.update(values)
    with path.open("wb") as fh:
        tomli_w.dump(data, fh)
    # Re-validate by constructing Settings (raises if the file is now invalid).
    load_settings()


# --- PAT (secret) handling -------------------------------------------------


def get_token() -> str | None:
    """Resolve the PAT: keyring first, then ``JIRA_PAT`` env var.

    A missing or broken keyring (e.g. headless Linux without Secret Service)
    is treated like an empty one, so ``JIRA_PAT`` still works there.
    """
    import os

    try:
        token = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except KeyringError:
        token = None
    if token:
        return token
    return os.environ.get(PAT_ENV_VAR)


def save_token(token: str) -> bool:
    """Store the PAT in the OS keyring. Returns ``False`` if none is usable."""
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, token)
    except KeyringError:
        return False
    return True


def require_token() -> str:
    token = get_token()
    if not token:
        raise RuntimeError(
            "No Jira token found. Run `jiracli configure` to store one, "
            f"or set the {PAT_ENV_VAR} environment variable."
        )
    return token
