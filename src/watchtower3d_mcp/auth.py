"""Authentication for the HTTP (streamable-http / SSE) transports.

Enabled by default: an HTTP transport refuses to start unless at least one method is
configured, or authentication is explicitly disabled (e.g. behind an authenticating proxy).

Methods (either or both):
  * Static bearer token
      MCP_AUTH_TOKEN       Token(s) clients send as "Authorization: Bearer <token>".
                           Comma-separate several to rotate without downtime.
      MCP_AUTH_TOKEN_FILE  Read the token(s) from a file instead (e.g. a Docker secret).
  * OAuth 2.1 access tokens (JWTs) from an external OIDC provider: see oauth.py
      (MCP_OAUTH_ISSUER, MCP_OAUTH_RESOURCE_URL, ...).

  MCP_AUTH_DISABLED    "true" to turn authentication off. Not recommended.
"""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .oauth import (
    OAuthConfigError,
    OAuthSettings,
    OAuthUnavailable,
    OAuthValidator,
    TokenRejected,
    load_oauth_settings,
    logger,
    looks_like_jwt,
)

MIN_TOKEN_LENGTH = 16
# Example values in the README / .env.example start with this and are rejected.
PLACEHOLDER_PREFIX = "CHANGE_ME"

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class AuthConfigError(ValueError):
    """Raised when HTTP authentication is misconfigured."""


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"", "0", "false", "no", "off"}

_MISSING_TOKEN_HELP = (
    "Authentication is required for HTTP transports, but none is configured.\n"
    "  Static token:   openssl rand -hex 32, then set MCP_AUTH_TOKEN=<token>\n"
    "                  (or MCP_AUTH_TOKEN_FILE=/run/secrets/<file>); clients send Authorization: Bearer <token>\n"
    "  OAuth:          set MCP_OAUTH_ISSUER and MCP_OAUTH_RESOURCE_URL (see README)\n"
    "Only if an upstream reverse proxy already authenticates requests, set MCP_AUTH_DISABLED=true."
)


@dataclass(frozen=True)
class AuthSettings:
    """Resolved HTTP authentication settings. Disabled when neither method is configured."""

    tokens: tuple[str, ...] = ()
    oauth: OAuthSettings | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.tokens) or self.oauth is not None


def _parse_tokens(raw: str, source: str) -> tuple[str, ...]:
    tokens = tuple(t.strip() for t in raw.replace("\n", ",").split(",") if t.strip())
    if not tokens:
        raise AuthConfigError(f"{source} is set but contains no token.\n\n{_MISSING_TOKEN_HELP}")
    for t in tokens:
        if len(t) < MIN_TOKEN_LENGTH:
            raise AuthConfigError(
                f"{source}: tokens must be at least {MIN_TOKEN_LENGTH} characters "
                "(generate one with: openssl rand -hex 32)."
            )
        if any(c.isspace() for c in t):
            raise AuthConfigError(f"{source}: tokens must not contain whitespace.")
        if t.upper().startswith(PLACEHOLDER_PREFIX):
            raise AuthConfigError(
                f"{source} still has the example placeholder value. "
                "Replace it with a real secret (generate one with: openssl rand -hex 32)."
            )
    return tokens


def _load_static_tokens(env: Mapping[str, str]) -> tuple[str, ...]:
    token = env.get("MCP_AUTH_TOKEN", "")
    token_file = env.get("MCP_AUTH_TOKEN_FILE", "").strip()
    if token and token_file:
        raise AuthConfigError("Set either MCP_AUTH_TOKEN or MCP_AUTH_TOKEN_FILE, not both.")
    if token_file:
        try:
            content = Path(token_file).read_text()
        except OSError as exc:
            raise AuthConfigError(f"Cannot read MCP_AUTH_TOKEN_FILE {token_file!r}: {exc}") from exc
        return _parse_tokens(content, "MCP_AUTH_TOKEN_FILE")
    if token:
        return _parse_tokens(token, "MCP_AUTH_TOKEN")
    return ()


def load_auth_settings(env: Mapping[str, str] | None = None) -> AuthSettings:
    """Resolve authentication settings from the environment."""
    env = os.environ if env is None else env

    disabled_raw = env.get("MCP_AUTH_DISABLED", "").strip().lower()
    if disabled_raw not in _TRUE | _FALSE:
        raise AuthConfigError(f"MCP_AUTH_DISABLED must be true or false, got: {disabled_raw!r}")

    configured = [k for k in ("MCP_AUTH_TOKEN", "MCP_AUTH_TOKEN_FILE", "MCP_OAUTH_ISSUER") if env.get(k, "").strip()]
    if disabled_raw in _TRUE:
        if configured:
            raise AuthConfigError(
                f"MCP_AUTH_DISABLED=true conflicts with {', '.join(configured)}; remove one or the other."
            )
        return AuthSettings()

    tokens = _load_static_tokens(env)
    try:
        oauth = load_oauth_settings(env)
    except OAuthConfigError as exc:
        raise AuthConfigError(str(exc)) from exc
    if not tokens and oauth is None:
        raise AuthConfigError(_MISSING_TOKEN_HELP)
    return AuthSettings(tokens=tokens, oauth=oauth)


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


class BearerAuthMiddleware:
    """ASGI middleware that requires a valid bearer credential on every HTTP request.

    A request is accepted if its bearer token matches a static token (constant-time) or,
    when OAuth is configured, is a valid access token from the identity provider.
    When OAuth is configured it also serves RFC 9728 Protected Resource Metadata.
    Non-HTTP scopes (lifespan) pass through untouched so the MCP session manager starts.
    """

    def __init__(
        self,
        app: ASGIApp,
        tokens: tuple[str, ...] = (),
        oauth: OAuthValidator | None = None,
    ) -> None:
        if not tokens and oauth is None:
            raise ValueError("BearerAuthMiddleware requires a static token or an OAuth validator")
        self.app = app
        self._tokens = tuple(t.encode() for t in tokens)
        self._oauth = oauth
        self._metadata_paths = oauth.settings.metadata_paths if oauth else frozenset()

    @staticmethod
    def _bearer(scope: Scope) -> bytes | None:
        header = b""
        for name, value in scope.get("headers") or []:
            if name.lower() == b"authorization":
                header = value
                break
        scheme, _, presented = header.partition(b" ")
        presented = presented.strip()
        if scheme.lower() != b"bearer" or not presented:
            return None
        return presented

    def _matches_static(self, presented: bytes) -> bool:
        # Compare against every token (no early exit) in constant time per token.
        ok = False
        for token in self._tokens:
            ok |= hmac.compare_digest(presented, token)
        return ok

    def _challenge(self, error: str | None = None, description: str | None = None) -> bytes:
        parts = ['Bearer realm="watchtower3d-mcp"']
        if self._oauth is not None:
            settings = self._oauth.settings
            parts.append(f'resource_metadata="{settings.resource_metadata_url}"')
            if settings.required_scopes:
                parts.append(f'scope="{_quote(" ".join(settings.required_scopes))}"')
        if error:
            parts.append(f'error="{error}"')
        if description:
            parts.append(f'error_description="{_quote(description)}"')
        return ", ".join(parts).encode()

    async def _respond(
        self, send: Send, status: int, body: dict[str, Any], extra_headers: list[tuple[bytes, bytes]] = ()
    ) -> None:
        data = json.dumps(body).encode()
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(data)).encode()),
                (b"cache-control", b"no-store"),
                *extra_headers,
            ],
        })
        await send({"type": "http.response.body", "body": data})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if self._oauth is not None and scope.get("path") in self._metadata_paths:
            if scope.get("method") in ("GET", "HEAD"):
                await self._respond(
                    send, 200, self._oauth.settings.resource_metadata(),
                    [(b"access-control-allow-origin", b"*")],
                )
            else:
                await self._respond(send, 405, {"error": "method_not_allowed"}, [(b"allow", b"GET, HEAD")])
            return

        presented = self._bearer(scope)
        if presented is None:
            await self._respond(
                send, 401, {"error": "unauthorized", "message": "Missing bearer token."},
                [(b"www-authenticate", self._challenge())],
            )
            return

        if self._tokens and self._matches_static(presented):
            await self.app(scope, receive, send)
            return

        if self._oauth is not None and looks_like_jwt(presented.decode("ascii", "replace")):
            try:
                claims = await self._oauth.validate(presented.decode("ascii"))
            except TokenRejected as exc:
                logger.info("Rejected OAuth token: %s", exc.description)
                await self._respond(
                    send, exc.status, {"error": exc.error, "message": exc.description},
                    [(b"www-authenticate", self._challenge(exc.error, exc.description))],
                )
                return
            except OAuthUnavailable as exc:
                logger.error("OAuth validation unavailable: %s", exc)
                await self._respond(
                    send, 503, {"error": "temporarily_unavailable",
                                "message": "Cannot reach the identity provider to validate the token."},
                    [(b"retry-after", b"30")],
                )
                return
            scope = {**scope, "state": {**scope.get("state", {}), "oauth_claims": claims}}
            await self.app(scope, receive, send)
            return

        await self._respond(
            send, 401, {"error": "invalid_token", "message": "Invalid bearer token."},
            [(b"www-authenticate", self._challenge("invalid_token"))],
        )
