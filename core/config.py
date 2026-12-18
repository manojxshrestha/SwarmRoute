"""
SwarmRoute configuration.

All settings come from environment variables or a local .env file. Secrets are
never written to logs or returned by any endpoint. Validation happens once at
startup so a misconfigured gateway fails immediately, not on the first request.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Load .env file into os.environ so model_validator can read numbered keys
load_dotenv()

log = logging.getLogger("swarmroute.config")

# Provider name -> environment variable holding its API key.
SUPPORTED_PROVIDERS: dict[str, str] = {
    "openrouter": "OPENROUTER_API_KEY",
    "requesty": "REQUESTY_API_KEY",
    "vaaya": "VAAYA_API_KEY",
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "zabio": "ZABIO_API_KEY",
}

# Providers that support multi-key rotation (numbered env vars: PROVIDER_KEY_1, _2, ...)
MULTI_KEY_PROVIDERS: frozenset[str] = frozenset(
    {"openrouter", "requesty", "vaaya", "groq", "gemini", "cloudflare", "zabio"}
)


class ConfigError(ValueError):
    """Raised when SwarmRoute cannot start with the given configuration."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    # --- providers -------------------------------------------------------
    # Comma-separated, in priority order.
    swarm_providers: str = Field(default="openrouter", alias="SWARM_PROVIDERS")
    # Legacy single key (still supported for backward compatibility)
    openrouter_api_key: str | None = Field(default=None, alias="OPENROUTER_API_KEY")
    # Single-key free-tier providers (one key each).
    requesty_api_key: str | None = Field(default=None, alias="REQUESTY_API_KEY")
    vaaya_api_key: str | None = Field(default=None, alias="VAAYA_API_KEY")
    groq_api_key: str | None = Field(default=None, alias="GROQ_API_KEY")
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    cloudflare_api_token: str | None = Field(default=None, alias="CLOUDFLARE_API_TOKEN")
    cloudflare_account_id: str | None = Field(default=None, alias="CLOUDFLARE_ACCOUNT_ID")
    zabio_api_key: str | None = Field(default=None, alias="ZABIO_API_KEY")

    # --- server ----------------------------------------------------------
    swarm_host: str = Field(default="127.0.0.1", alias="SWARM_HOST")
    swarm_port: int = Field(default=20180, alias="SWARM_PORT")
    # Optional. When set, OpenCode must send it as its API key. The OpenRouter
    # key is never exposed to clients either way.
    swarm_client_api_key: str | None = Field(default=None, alias="SWARM_CLIENT_API_KEY")

    # --- routing ---------------------------------------------------------
    swarm_mode: Literal["auto", "pinned", "swarm"] = Field(default="auto", alias="SWARM_MODE")
    swarm_preferred_models: str = Field(default="", alias="SWARM_PREFERRED_MODELS")
    swarm_free_only: bool = Field(default=True, alias="SWARM_FREE_ONLY")
    swarm_max_retries: int = Field(default=5, ge=1, le=20, alias="SWARM_MAX_RETRIES")
    swarm_swarm_size: int = Field(default=3, ge=1, le=6, alias="SWARM_SWARM_SIZE")

    # --- cooldowns and refresh ------------------------------------------
    swarm_model_cooldown_seconds: int = Field(default=60, ge=1, alias="SWARM_MODEL_COOLDOWN_SECONDS")
    swarm_provider_cooldown_seconds: int = Field(default=300, ge=1, alias="SWARM_PROVIDER_COOLDOWN_SECONDS")
    swarm_max_cooldown_seconds: int = Field(default=3600, ge=1, alias="SWARM_MAX_COOLDOWN_SECONDS")
    swarm_model_refresh_seconds: int = Field(default=3600, ge=30, alias="SWARM_MODEL_REFRESH_SECONDS")

    # --- timeouts --------------------------------------------------------
    swarm_request_timeout_seconds: float = Field(default=120.0, gt=0, alias="SWARM_REQUEST_TIMEOUT_SECONDS")
    swarm_connect_timeout_seconds: float = Field(default=10.0, gt=0, alias="SWARM_CONNECT_TIMEOUT_SECONDS")
    # Max gap between SSE chunks before the upstream stream is considered dead.
    swarm_stream_idle_timeout_seconds: float = Field(default=90.0, gt=0, alias="SWARM_STREAM_IDLE_TIMEOUT_SECONDS")

    # --- storage / logging ----------------------------------------------
    swarm_db_path: str = Field(default="swarmroute.sqlite3", alias="SWARM_DB_PATH")
    swarm_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(default="INFO", alias="SWARM_LOG_LEVEL")

    # ---------------------------------------------------------------------
    # Field-level cleanup
    # ---------------------------------------------------------------------

    @field_validator(
        "openrouter_api_key",
        "requesty_api_key",
        "vaaya_api_key",
        "groq_api_key",
        "gemini_api_key",
        "cloudflare_api_token",
        "cloudflare_account_id",
        "zabio_api_key",
        "swarm_client_api_key",
        mode="before",
    )
    @classmethod
    def _strip_or_none(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip().strip('"').strip("'")
            return value or None
        return value

    @model_validator(mode="after")
    def _collect_all_provider_keys(self) -> "Settings":
        """
        Collect PROVIDER_KEY_1, _2, _3... from environment for all multi-key providers.
        Runs after field validation so .env file has been loaded into os.environ.
        """
        # Map provider name to its base env var name (without _N suffix)
        provider_env_map: dict[str, str] = {
            "openrouter": "OPENROUTER_API_KEY",
            "requesty": "REQUESTY_API_KEY",
            "vaaya": "VAAYA_API_KEY",
            "groq": "GROQ_API_KEY",
            "gemini": "GEMINI_API_KEY",
            "cloudflare": "CLOUDFLARE_API_TOKEN",
            "zabio": "ZABIO_API_KEY",
        }

        for provider, base_env in provider_env_map.items():
            if provider not in MULTI_KEY_PROVIDERS:
                continue
            keys = []
            for i in range(1, 100):
                key = os.environ.get(f"{base_env}_{i}")
                if key:
                    key = key.strip().strip('"').strip("'")
                    if key:
                        keys.append(key)
                elif i == 1:
                    break
                else:
                    break
            if keys:
                setattr(self, f"_{provider}_keys", keys)
        return self

    @field_validator("swarm_port")
    @classmethod
    def _valid_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("SWARM_PORT must be between 1 and 65535")
        return value

    @field_validator("swarm_db_path")
    @classmethod
    def _non_empty_path(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("SWARM_DB_PATH must not be empty")
        return value

    @model_validator(mode="after")
    def _coherent_timeouts(self) -> "Settings":
        if self.swarm_connect_timeout_seconds > self.swarm_request_timeout_seconds:
            raise ValueError(
                "SWARM_CONNECT_TIMEOUT_SECONDS must not exceed SWARM_REQUEST_TIMEOUT_SECONDS"
            )
        return self

    # ---------------------------------------------------------------------
    # Derived values
    # ---------------------------------------------------------------------

    @property
    def providers(self) -> list[str]:
        """Enabled provider names, lowercased, de-duplicated, order preserved."""
        seen: set[str] = set()
        out: list[str] = []
        for part in self.swarm_providers.split(","):
            name = part.strip().lower()
            if name and name not in seen:
                seen.add(name)
                out.append(name)
        return out

    @property
    def preferred_models(self) -> list[str]:
        """Model references for PINNED mode, as written by the user."""
        return [m.strip() for m in self.swarm_preferred_models.split(",") if m.strip()]

    def provider_keys(self, provider: str) -> list[str]:
        """
        All configured API keys for a provider in priority order.

        Sources (in order):
        1. Numbered keys: PROVIDER_KEY_1, PROVIDER_KEY_2, ... (from model_validator)
        2. Legacy single key: PROVIDER_KEY
        3. Comma-separated fallback (legacy): PROVIDER_KEY="key1,key2"
        """
        # 1. Numbered keys collected by model_validator
        keys = getattr(self, f"_{provider}_keys", None)
        if keys:
            return keys

        # 2. Legacy single key (if no numbered keys)
        env_name = SUPPORTED_PROVIDERS.get(provider)
        if env_name is None:
            return []
        legacy_key = getattr(self, env_name.lower(), None)
        if legacy_key:
            # Check if it's comma-separated (legacy multi-key format)
            if "," in legacy_key:
                return [k.strip() for k in legacy_key.split(",") if k.strip()]
            return [legacy_key]

        return []

    @property
    def openrouter_keys(self) -> list[str]:
        """Backward-compatible property for OpenRouter keys."""
        return self.provider_keys("openrouter")

    def api_key_for(self, provider: str) -> str | None:
        """Primary key for a provider (first in rotation order)."""
        keys = self.provider_keys(provider)
        return keys[0] if keys else None

    @property
    def is_localhost(self) -> bool:
        return self.swarm_host in {"127.0.0.1", "localhost", "::1"}

    # ---------------------------------------------------------------------
    # Startup validation
    # ---------------------------------------------------------------------

    def validate_runtime(self) -> "Settings":
        """Fail fast with an actionable message. Called once by get_settings()."""
        names = self.providers
        if not names:
            raise ConfigError("SWARM_PROVIDERS is empty. Set SWARM_PROVIDERS=openrouter")

        unsupported = [n for n in names if n not in SUPPORTED_PROVIDERS]
        if unsupported:
            raise ConfigError(
                f"Unsupported provider(s) in SWARM_PROVIDERS: {', '.join(unsupported)}. "
                f"Supported: {', '.join(SUPPORTED_PROVIDERS)}"
            )

        # Validate keys for every enabled provider.
        for name in names:
            keys = self.provider_keys(name)
            if not keys:
                env_name = SUPPORTED_PROVIDERS[name]
                suffix = " (or legacy single key)" if name != "cloudflare" else ""
                raise ConfigError(
                    f"No {name} API key configured. Set {env_name}_1 (and optionally _2, _3...){suffix}, "
                    f"or remove {name} from SWARM_PROVIDERS."
                )
            # Warn for OpenRouter keys not starting with sk-or-
            if name == "openrouter":
                for i, key in enumerate(keys, 1):
                    if not key.startswith("sk-or-"):
                        log.warning(
                            "OpenRouter key #%d does not start with 'sk-or-'. "
                            "Check you pasted a current OpenRouter key.", i
                        )

        if "cloudflare" in names and not self.cloudflare_account_id:
            raise ConfigError(
                "No Cloudflare account ID configured. Set CLOUDFLARE_ACCOUNT_ID or remove cloudflare from SWARM_PROVIDERS."
            )

        if self.swarm_mode == "pinned" and not self.preferred_models:
            raise ConfigError(
                "SWARM_MODE=pinned requires SWARM_PREFERRED_MODELS, "
                "e.g. SWARM_PREFERRED_MODELS=openrouter/qwen/qwen3-coder:free"
            )

        if not self.is_localhost and not self.swarm_client_api_key:
            raise ConfigError(
                f"SWARM_HOST={self.swarm_host} exposes SwarmRoute beyond localhost. "
                "Set SWARM_CLIENT_API_KEY, or bind to 127.0.0.1."
            )

        if self.is_localhost and not self.swarm_client_api_key:
            log.warning(
                "SWARM_CLIENT_API_KEY is not set. Any local process can use this gateway."
            )

        return self

    def redacted(self) -> dict[str, object]:
        """Safe snapshot for logs and debugging. Never includes raw secrets."""
        key_counts = {n: len(self.provider_keys(n)) for n in self.providers}
        return {
            "providers": self.providers,
            "host": self.swarm_host,
            "port": self.swarm_port,
            "mode": self.swarm_mode,
            "preferred_models": self.preferred_models,
            "free_only": self.swarm_free_only,
            "max_retries": self.swarm_max_retries,
            "swarm_size": self.swarm_swarm_size,
            "model_cooldown_s": self.swarm_model_cooldown_seconds,
            "provider_cooldown_s": self.swarm_provider_cooldown_seconds,
            "model_refresh_s": self.swarm_model_refresh_seconds,
            "db_path": self.swarm_db_path,
            "client_auth": bool(self.swarm_client_api_key),
            "key_counts": key_counts,
            "cloudflare_account_configured": bool(self.cloudflare_account_id),
            "keys_configured": {n: bool(self.api_key_for(n)) for n in self.providers},
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings. Cached so .env is read once."""
    try:
        settings = Settings()
    except Exception as exc:  # pydantic validation error
        raise ConfigError(f"Invalid SwarmRoute configuration: {exc}") from exc
    return settings.validate_runtime()


def reset_settings_cache() -> None:
    """For tests that change environment variables between cases."""
    get_settings.cache_clear()
