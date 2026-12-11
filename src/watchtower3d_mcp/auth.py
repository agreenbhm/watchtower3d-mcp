"""Bearer-token authentication for the HTTP (streamable-http / SSE) transports.

Enabled by default: an HTTP transport refuses to start unless a token is configured
or authentication is explicitly disabled (e.g. behind an authenticating reverse proxy).

Environment:
  MCP_AUTH_TOKEN       Token(s) clients must send as "Authorization: Bearer <token>".
                       Comma-separate several to rotate without downtime.
  MCP_AUTH_TOKEN_FILE  Read the token(s) from a file instead (e.g. a Docker secret).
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
    "Authentication is required for HTTP transports, but no token is configured.\n"
    "  Generate one:   openssl rand -hex 32\n"
    "  Then set:       MCP_AUTH_TOKEN=<token>   (or MCP_AUTH_TOKEN_FILE=/run/secrets/<file>)\n"
    "  Clients send:   Authorization: Bearer <token>\n"
    "Only if an upstream reverse proxy already authenticates requests, set MCP_AUTH_DISABLED=true."
)


@dataclass(frozen=True)
class AuthSettings:
    """Resolved HTTP authentication settings. ``tokens`` is empty when disabled."""

    tokens: tuple[str, ...]

    @property
    def enabled(self) -> bool:
        return bool(self.tokens)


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


def load_auth_settings(env: Mapping[str, str] | None = None) -> AuthSettings:
    """Resolve authentication settings from the environment."""
    env = os.environ if env is None else env

    disabled_raw = env.get("MCP_AUTH_DISABLED", "").strip().lower()
    if disabled_raw not in _TRUE | _FALSE:
        raise AuthConfigError(f"MCP_AUTH_DISABLED must be true or false, got: {disabled_raw!r}")

    token = env.get("MCP_AUTH_TOKEN", "")
    token_file = env.get("MCP_AUTH_TOKEN_FILE", "").strip()

    if disabled_raw in _TRUE:
        if token or token_file:
            raise AuthConfigError(
                "MCP_AUTH_DISABLED=true conflicts with MCP_AUTH_TOKEN / MCP_AUTH_TOKEN_FILE; set only one."
            )
        return AuthSettings(tokens=())

    if token and token_file:
        raise AuthConfigError("Set either MCP_AUTH_TOKEN or MCP_AUTH_TOKEN_FILE, not both.")
    if token_file:
        try:
            content = Path(token_file).read_text()
        except OSError as exc:
            raise AuthConfigError(f"Cannot read MCP_AUTH_TOKEN_FILE {token_file!r}: {exc}") from exc
        return AuthSettings(tokens=_parse_tokens(content, "MCP_AUTH_TOKEN_FILE"))
    if token:
        return AuthSettings(tokens=_parse_tokens(token, "MCP_AUTH_TOKEN"))
    raise AuthConfigError(_MISSING_TOKEN_HELP)


class BearerAuthMiddleware:
    """ASGI middleware that requires ``Authorization: Bearer <token>`` on every HTTP request.

    Non-HTTP scopes (lifespan) pass through untouched so the MCP session manager starts normally.
    """

    def __init__(self, app: ASGIApp, tokens: tuple[str, ...]) -> None:
        if not tokens:
            raise ValueError("BearerAuthMiddleware requires at least one token")
        self.app = app
        self._tokens = tuple(t.encode() for t in tokens)

    def _authorized(self, scope: Scope) -> bool:
        header = b""
        for name, value in scope.get("headers") or []:
            if name.lower() == b"authorization":
                header = value
                break
        scheme, _, presented = header.partition(b" ")
        if scheme.lower() != b"bearer" or not presented:
            return False
        presented = presented.strip()
        # Compare against every token (no early exit) in constant time per token.
        ok = False
        for token in self._tokens:
            ok |= hmac.compare_digest(presented, token)
        return ok

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._authorized(scope):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized", "message": "Missing or invalid bearer token."}).encode()
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"www-authenticate", b'Bearer realm="watchtower3d-mcp"'),
            ],
        })
        await send({"type": "http.response.body", "body": body})
