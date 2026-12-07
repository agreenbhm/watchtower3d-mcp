"""Async HTTP client for the Watchtower 3D Public API v1.8.0."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from . import __version__
from .config import WatchtowerConfig, WatchtowerConfigError


@dataclass(frozen=True)
class RateLimitInfo:
    """Token-bucket rate limit metadata from Watchtower response headers."""

    limit: int | None = None
    remaining: int | None = None
    retry_after: int | None = None

    def to_dict(self) -> dict[str, int]:
        out: dict[str, int] = {}
        if self.limit is not None:
            out["limit"] = self.limit
        if self.remaining is not None:
            out["remaining"] = self.remaining
        if self.retry_after is not None:
            out["retry_after_seconds"] = self.retry_after
        return out


ERROR_CODE_HINTS: dict[str, str] = {
    "UNAUTHENTICATED": "Check WATCHTOWER_API_KEY (must be a valid, unexpired, non-revoked wt_... key).",
    "FEATURE_NOT_LICENSED": "This Watchtower instance's license tier does not include this API or feature.",
    "FORBIDDEN_SCOPE": "Your API key scope is too low (read < submit < control). Mint a key with a higher scope.",
    "FORBIDDEN": "The key owner's role or printer entitlements do not allow this action.",
    "NOT_FOUND": "Resource does not exist or is outside this key owner's licensed/entitled printer set.",
    "CONFIRM_REQUIRED": "This Tier-C command requires confirm=True.",
    "FORCE_REQUIRED": "This command requires admin-only force=True (and confirm=True).",
    "NOT_APPLICABLE": "Printer state guard refused the command (wrong state, offline, or power_off while printing without force=True).",
    "STATE_UNKNOWN": "Printer state cannot be read; Watchtower safety guards fail closed.",
    "STALE_JOB": "The job_id is no longer the live job on its printer (already completed, cancelled, or still queued).",
    "IDENTITY_LOCKED": "Every field sent is owned by the spool's RFID tag; nothing changed.",
    "INSUFFICIENT_FILAMENT": "Requested usage exceeds the spool's remaining_weight; nothing was deducted.",
    "DUPLICATE_ORDER": "An order with this external_order_id already exists; see details for order_id and order_number.",
    "TAG_IN_USE": "Another live spool already carries this integration_tag_uid.",
    "RATE_LIMITED": "Rate limit or Tier-C 10s cooldown hit. Wait retry_after seconds before retrying.",
}


class WatchtowerAPIError(RuntimeError):
    """Structured error raised when Watchtower returns an HTTP 4xx/5xx response."""

    def __init__(
        self,
        *,
        status_code: int,
        message: str,
        error_code: str | None = None,
        details: Any = None,
        rate_limit: RateLimitInfo | None = None,
    ) -> None:
        self.status_code = status_code
        self.message = message
        self.error_code = error_code
        self.details = details
        self.rate_limit = rate_limit
        super().__init__(self.format_message())

    def format_message(self) -> str:
        code_part = f" [{self.error_code}]" if self.error_code else ""
        parts = [f"Watchtower API error (HTTP {self.status_code}){code_part}: {self.message}"]
        if self.rate_limit and self.rate_limit.retry_after is not None:
            parts.append(f"Retry-After: {self.rate_limit.retry_after}s")
        if self.details is not None:
            parts.append(f"Details: {self.details}")
        if self.error_code and self.error_code in ERROR_CODE_HINTS:
            parts.append(f"Hint: {ERROR_CODE_HINTS[self.error_code]}")
        return " | ".join(parts)


def _parse_int_header(headers: httpx.Headers, name: str) -> int | None:
    raw = headers.get(name)
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _extract_rate_limit(headers: httpx.Headers) -> RateLimitInfo | None:
    limit = _parse_int_header(headers, "RateLimit-Limit")
    remaining = _parse_int_header(headers, "RateLimit-Remaining")
    retry_after = _parse_int_header(headers, "Retry-After")
    if limit is None and remaining is None and retry_after is None:
        return None
    return RateLimitInfo(limit=limit, remaining=remaining, retry_after=retry_after)


def encode_path_segment(value: str) -> str:
    """Safely percent-encode a single URL path segment (e.g. printer name with spaces)."""
    return quote(value, safe="")


class WatchtowerClient:
    """Async HTTP client wrapping Watchtower Public API v1.8.0."""

    def __init__(
        self,
        config: WatchtowerConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.base_url,
            timeout=config.timeout,
            verify=config.verify_ssl,
            transport=transport,
            headers={
                "Accept": "application/json",
                "User-Agent": f"watchtower3d-mcp/{__version__}",
            },
        )
        self.last_rate_limit: RateLimitInfo | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "WatchtowerClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    def _auth_headers(self, require_auth: bool) -> dict[str, str]:
        if not self.config.api_key:
            if require_auth:
                raise WatchtowerConfigError(
                    "WATCHTOWER_API_KEY is required for this endpoint. "
                    "Mint an API key in Watchtower (My Account -> API Keys)."
                )
            return {}
        if self.config.auth_mode == "x-api-key":
            return {"X-API-Key": self.config.api_key}
        return {"Authorization": f"Bearer {self.config.api_key}"}

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        require_auth: bool = True,
    ) -> dict[str, Any]:
        """Send an HTTP request to Watchtower, unwrap the v1 envelope, and handle errors."""
        headers = self._auth_headers(require_auth)
        try:
            response = await self._client.request(
                method,
                path,
                params=params,
                json=json_body,
                files=files,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise WatchtowerAPIError(
                status_code=504,
                message=f"Request to {method} {path} timed out after {self.config.timeout}s.",
            ) from exc
        except httpx.RequestError as exc:
            raise WatchtowerAPIError(
                status_code=503,
                message=f"Could not reach Watchtower at {self.config.base_url}: {exc}",
            ) from exc

        rate_limit = _extract_rate_limit(response.headers)
        if rate_limit is not None:
            self.last_rate_limit = rate_limit

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code >= 400 or (
            isinstance(payload, dict) and payload.get("success") is False
        ):
            if isinstance(payload, dict):
                message = str(payload.get("error") or response.reason_phrase or "Request failed")
                error_code = payload.get("error_code")
                details = payload.get("details")
            else:
                message = response.text.strip() or response.reason_phrase or "Request failed"
                error_code = None
                details = None
            raise WatchtowerAPIError(
                status_code=response.status_code,
                message=message,
                error_code=error_code,
                details=details,
                rate_limit=rate_limit,
            )

        result: dict[str, Any] = {}
        if isinstance(payload, dict):
            if "data" in payload:
                result["data"] = payload["data"]
            else:
                result["data"] = payload
            if "message" in payload and payload["message"] is not None:
                result["message"] = payload["message"]
        else:
            result["data"] = payload

        if rate_limit is not None:
            result["rate_limit"] = rate_limit.to_dict()
        return result
