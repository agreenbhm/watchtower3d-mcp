"""Configuration loading for the Watchtower 3D MCP server."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

API_PREFIX = "/api/public/v1"


class WatchtowerConfigError(ValueError):
    """Raised when required Watchtower configuration is missing or invalid."""


def normalize_base_url(url: str) -> str:
    """Normalize a Watchtower base URL so it ends with /api/public/v1."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise WatchtowerConfigError(
            "WATCHTOWER_URL is required (e.g. http://192.168.1.50:8080)."
        )
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise WatchtowerConfigError(
            f"WATCHTOWER_URL must start with http:// or https://, got: {url!r}"
        )
    if cleaned.endswith(API_PREFIX):
        return cleaned
    return f"{cleaned}{API_PREFIX}"


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise WatchtowerConfigError(f"Invalid boolean value: {value!r}")


@dataclass(frozen=True)
class WatchtowerConfig:
    """Runtime connection settings for a Watchtower 3D instance."""

    base_url: str
    api_key: str | None = None
    auth_mode: Literal["bearer", "x-api-key"] = "bearer"
    timeout: float = 30.0
    verify_ssl: bool = False

    def __post_init__(self) -> None:
        normalized = normalize_base_url(self.base_url)
        object.__setattr__(self, "base_url", normalized)
        if self.auth_mode not in ("bearer", "x-api-key"):
            raise WatchtowerConfigError(
                f"WATCHTOWER_AUTH_MODE must be 'bearer' or 'x-api-key', got: {self.auth_mode!r}"
            )
        if self.timeout <= 0:
            raise WatchtowerConfigError("WATCHTOWER_TIMEOUT must be greater than 0.")

    @classmethod
    def from_env(cls) -> "WatchtowerConfig":
        """Build configuration from environment variables."""
        raw_url = os.environ.get("WATCHTOWER_URL", "")
        api_key = os.environ.get("WATCHTOWER_API_KEY") or None
        auth_mode_raw = os.environ.get("WATCHTOWER_AUTH_MODE", "bearer").strip().lower()
        if auth_mode_raw not in ("bearer", "x-api-key"):
            raise WatchtowerConfigError(
                f"WATCHTOWER_AUTH_MODE must be 'bearer' or 'x-api-key', got: {auth_mode_raw!r}"
            )
        timeout_raw = os.environ.get("WATCHTOWER_TIMEOUT", "30").strip()
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise WatchtowerConfigError(
                f"WATCHTOWER_TIMEOUT must be a number, got: {timeout_raw!r}"
            ) from exc
        verify_ssl = _parse_bool(os.environ.get("WATCHTOWER_VERIFY_SSL"), default=False)
        return cls(
            base_url=raw_url,
            api_key=api_key,
            auth_mode=auth_mode_raw,  # type: ignore[arg-type]
            timeout=timeout,
            verify_ssl=verify_ssl,
        )
