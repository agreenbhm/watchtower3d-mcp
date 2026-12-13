"""OAuth 2.1 resource-server support: validate JWT access tokens from an external OIDC provider.

The MCP server never issues tokens. It:
  * publishes RFC 9728 Protected Resource Metadata naming your identity provider, so MCP
    clients can discover where to log in;
  * validates bearer JWTs (signature via the provider's JWKS, issuer, audience, expiry,
    not-before, optional required scopes).

Environment:
  MCP_OAUTH_ISSUER           Issuer URL of the identity provider. Setting it enables OAuth.
  MCP_OAUTH_RESOURCE_URL     Public URL of this MCP endpoint, e.g. https://mcp.example.com/mcp
  MCP_OAUTH_AUDIENCE         Accepted "aud" value(s), comma-separated. Default: the resource URL.
  MCP_OAUTH_REQUIRED_SCOPES  Scopes every token must carry (space- or comma-separated).
  MCP_OAUTH_JWKS_URI         Override the JWKS URL (default: from the provider's discovery document).
  MCP_OAUTH_ALGORITHMS       Allowed signing algorithms (default: RS*/PS*/ES*/EdDSA; never HS* or none).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
import jwt
from jwt import PyJWK, PyJWKSet

logger = logging.getLogger("watchtower3d_mcp.auth")

DEFAULT_ALGORITHMS = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA",
)
_FORBIDDEN_ALGORITHMS = {"none", "HS256", "HS384", "HS512"}
CLOCK_LEEWAY_SECONDS = 60
JWKS_TTL_SECONDS = 900
JWKS_MIN_REFRESH_SECONDS = 60  # rate-limit refetches triggered by unknown key IDs
HTTP_TIMEOUT_SECONDS = 10.0
METADATA_PATH = "/.well-known/oauth-protected-resource"


class OAuthConfigError(ValueError):
    """Raised when OAuth settings are invalid."""


class TokenRejected(Exception):
    """A presented token failed validation. ``error`` is an RFC 6750 error code."""

    def __init__(self, error: str, description: str, status: int = 401) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


class OAuthUnavailable(Exception):
    """The identity provider's metadata or keys could not be fetched."""


def _is_local(host: str | None) -> bool:
    return host in {"localhost", "127.0.0.1", "::1"}


def _require_url(value: str, name: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"https", "http"} or not parts.netloc:
        raise OAuthConfigError(f"{name} must be an absolute http(s) URL, got: {value!r}")
    if parts.scheme == "http" and not _is_local(parts.hostname):
        raise OAuthConfigError(f"{name} must use https (http is only allowed for localhost): {value!r}")
    if parts.query or parts.fragment:
        raise OAuthConfigError(f"{name} must not contain a query or fragment: {value!r}")
    return value


def _split(value: str) -> tuple[str, ...]:
    return tuple(v for v in value.replace(",", " ").split() if v)


@dataclass(frozen=True)
class OAuthSettings:
    issuer: str
    resource_url: str
    audiences: tuple[str, ...]
    required_scopes: tuple[str, ...] = ()
    jwks_uri: str | None = None
    algorithms: tuple[str, ...] = DEFAULT_ALGORITHMS

    @property
    def resource_metadata_url(self) -> str:
        parts = urlsplit(self.resource_url)
        path = parts.path.rstrip("/")
        return f"{parts.scheme}://{parts.netloc}{METADATA_PATH}{path}"

    @property
    def metadata_paths(self) -> frozenset[str]:
        path = urlsplit(self.resource_url).path.rstrip("/")
        return frozenset({METADATA_PATH, f"{METADATA_PATH}{path}"})

    def resource_metadata(self) -> dict[str, Any]:
        """RFC 9728 Protected Resource Metadata document."""
        doc: dict[str, Any] = {
            "resource": self.resource_url,
            "authorization_servers": [self.issuer],
            "bearer_methods_supported": ["header"],
            "resource_name": "Watchtower 3D MCP",
        }
        if self.required_scopes:
            doc["scopes_supported"] = list(self.required_scopes)
        return doc


def load_oauth_settings(env: Mapping[str, str]) -> OAuthSettings | None:
    """Return OAuth settings, or None when MCP_OAUTH_ISSUER is not set."""
    issuer = env.get("MCP_OAUTH_ISSUER", "").strip()
    others = [k for k in (
        "MCP_OAUTH_RESOURCE_URL", "MCP_OAUTH_AUDIENCE", "MCP_OAUTH_REQUIRED_SCOPES",
        "MCP_OAUTH_JWKS_URI", "MCP_OAUTH_ALGORITHMS",
    ) if env.get(k, "").strip()]
    if not issuer:
        if others:
            raise OAuthConfigError(f"{', '.join(others)} set but MCP_OAUTH_ISSUER is missing.")
        return None
    _require_url(issuer, "MCP_OAUTH_ISSUER")

    resource_url = env.get("MCP_OAUTH_RESOURCE_URL", "").strip()
    if not resource_url:
        raise OAuthConfigError(
            "MCP_OAUTH_RESOURCE_URL is required with MCP_OAUTH_ISSUER: the public URL clients use "
            "for this endpoint, e.g. https://mcp.example.com/mcp"
        )
    _require_url(resource_url, "MCP_OAUTH_RESOURCE_URL")

    audiences = _split(env.get("MCP_OAUTH_AUDIENCE", "")) or (resource_url,)

    jwks_uri = env.get("MCP_OAUTH_JWKS_URI", "").strip() or None
    if jwks_uri:
        _require_url(jwks_uri, "MCP_OAUTH_JWKS_URI")

    algorithms = _split(env.get("MCP_OAUTH_ALGORITHMS", "")) or DEFAULT_ALGORITHMS
    bad = [a for a in algorithms if a in _FORBIDDEN_ALGORITHMS or a not in DEFAULT_ALGORITHMS]
    if bad:
        raise OAuthConfigError(
            f"MCP_OAUTH_ALGORITHMS contains unsupported/unsafe algorithm(s): {', '.join(bad)}. "
            f"Allowed: {', '.join(DEFAULT_ALGORITHMS)}"
        )

    return OAuthSettings(
        issuer=issuer,
        resource_url=resource_url,
        audiences=audiences,
        required_scopes=_split(env.get("MCP_OAUTH_REQUIRED_SCOPES", "")),
        jwks_uri=jwks_uri,
        algorithms=algorithms,
    )


def _token_scopes(claims: Mapping[str, Any]) -> set[str]:
    scopes: set[str] = set()
    for claim in ("scope", "scp"):  # "scp" is used by Entra ID / Okta
        value = claims.get(claim)
        if isinstance(value, str):
            scopes.update(value.split())
        elif isinstance(value, list):
            scopes.update(str(v) for v in value)
    return scopes


def looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2


class OAuthValidator:
    """Validates access tokens against the provider's published keys, with caching."""

    def __init__(self, settings: OAuthSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self._issuer: str | None = None  # issuer as published by the provider
        self._jwks_uri: str | None = settings.jwks_uri
        self._keys: PyJWKSet | None = None
        self._keys_fetched_at = 0.0

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=True, transport=self._transport
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_json(self, url: str) -> dict[str, Any]:
        resp = await self._http().get(url, headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError(f"{url} did not return a JSON object")
        return data

    async def _discover(self) -> None:
        """Fetch the provider's metadata (OIDC discovery, then RFC 8414) and check its issuer."""
        issuer = self.settings.issuer
        base = issuer.rstrip("/")
        parts = urlsplit(base)
        candidates = [
            f"{base}/.well-known/openid-configuration",
            f"{parts.scheme}://{parts.netloc}/.well-known/oauth-authorization-server{parts.path}",
        ]
        errors = []
        for url in candidates:
            try:
                meta = await self._get_json(url)
            except (httpx.HTTPError, ValueError) as exc:
                errors.append(f"{url}: {exc}")
                continue
            published = str(meta.get("issuer", ""))
            if published.rstrip("/") != base:
                raise OAuthUnavailable(
                    f"Issuer mismatch: MCP_OAUTH_ISSUER is {issuer!r} but {url} reports {published!r}"
                )
            self._issuer = published
            if not self._jwks_uri:
                jwks_uri = meta.get("jwks_uri")
                if not jwks_uri:
                    raise OAuthUnavailable(f"{url} has no jwks_uri; set MCP_OAUTH_JWKS_URI")
                self._jwks_uri = str(jwks_uri)
            return
        raise OAuthUnavailable("Could not fetch identity provider metadata: " + "; ".join(errors))

    async def _refresh_keys(self, force: bool) -> None:
        async with self._lock:
            now = time.monotonic()
            age = now - self._keys_fetched_at
            if self._keys is not None:
                if not force and age < JWKS_TTL_SECONDS:
                    return
                if force and age < JWKS_MIN_REFRESH_SECONDS:
                    return
            try:
                if self._issuer is None:
                    await self._discover()
                assert self._jwks_uri is not None
                jwks = await self._get_json(self._jwks_uri)
                self._keys = PyJWKSet.from_dict(jwks)
                self._keys_fetched_at = now
                logger.info("Loaded %d signing key(s) from %s", len(self._keys.keys), self._jwks_uri)
            except (httpx.HTTPError, ValueError, jwt.PyJWTError, OAuthUnavailable) as exc:
                if self._keys is None:
                    raise OAuthUnavailable(str(exc)) from exc
                logger.warning("JWKS refresh failed, keeping cached keys: %s", exc)

    def _find_key(self, kid: str | None, alg: str) -> PyJWK | None:
        assert self._keys is not None
        keys = self._keys.keys
        if kid is not None:
            return next((k for k in keys if k.key_id == kid), None)
        candidates = [k for k in keys if k.public_key_use in (None, "sig")]
        return candidates[0] if len(candidates) == 1 else None

    async def validate(self, token: str) -> dict[str, Any]:
        """Return the token's claims, or raise TokenRejected / OAuthUnavailable."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise TokenRejected("invalid_token", "Malformed token") from exc
        alg = header.get("alg")
        if alg not in self.settings.algorithms:
            raise TokenRejected("invalid_token", f"Signing algorithm {alg!r} not allowed")
        kid = header.get("kid")

        await self._refresh_keys(force=False)
        key = self._find_key(kid, alg)
        if key is None:
            await self._refresh_keys(force=True)  # the provider may have rotated keys
            key = self._find_key(kid, alg)
        if key is None:
            raise TokenRejected("invalid_token", "Unknown signing key")

        try:
            claims = jwt.decode(
                token,
                key=key.key,
                algorithms=[alg],
                audience=list(self.settings.audiences),
                issuer=self._issuer,
                leeway=CLOCK_LEEWAY_SECONDS,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenRejected("invalid_token", "Token expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise TokenRejected("invalid_token", "Token audience not accepted") from exc
        except jwt.InvalidIssuerError as exc:
            raise TokenRejected("invalid_token", "Token issuer not accepted") from exc
        except jwt.PyJWTError as exc:
            raise TokenRejected("invalid_token", "Token validation failed") from exc

        missing = set(self.settings.required_scopes) - _token_scopes(claims)
        if missing:
            raise TokenRejected(
                "insufficient_scope", f"Missing required scope(s): {' '.join(sorted(missing))}", status=403
            )
        return claims
