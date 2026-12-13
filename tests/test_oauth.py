"""Tests for OAuth (external OIDC provider) access-token validation."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest import mock

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from jwt.algorithms import ECAlgorithm, RSAAlgorithm

from watchtower3d_mcp import oauth as oauth_mod
from watchtower3d_mcp.auth import AuthConfigError, BearerAuthMiddleware, load_auth_settings
from watchtower3d_mcp.oauth import OAuthValidator, load_oauth_settings

ISSUER = "https://idp.example.com/realms/home"
RESOURCE = "https://mcp.example.com/mcp"
STATIC = "s" * 32


def _rsa() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(key: Any, kid: str) -> dict[str, Any]:
    algo = RSAAlgorithm if isinstance(key, rsa.RSAPrivateKey) else ECAlgorithm
    d = algo.to_jwk(key.public_key(), as_dict=True)
    d.update(kid=kid, use="sig")
    return d


class FakeIdP:
    """Serves OIDC discovery + JWKS and counts requests."""

    def __init__(self, issuer: str = ISSUER, oidc: bool = True) -> None:
        self.issuer = issuer
        self.oidc = oidc
        self.keys: dict[str, Any] = {"k1": _rsa()}
        self.jwks_fetches = 0
        self.down = False
        self.published_issuer = issuer

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=request)
        url = str(request.url)
        base = self.issuer.rstrip("/")
        if url == f"{base}/.well-known/openid-configuration" and self.oidc:
            return httpx.Response(200, json={"issuer": self.published_issuer, "jwks_uri": f"{base}/jwks"})
        if url == "https://idp.example.com/.well-known/oauth-authorization-server/realms/home" and not self.oidc:
            return httpx.Response(200, json={"issuer": self.published_issuer, "jwks_uri": f"{base}/jwks"})
        if url == f"{base}/jwks":
            self.jwks_fetches += 1
            return httpx.Response(200, json={"keys": [_jwk(k, kid) for kid, k in self.keys.items()]})
        return httpx.Response(404)

    def token(self, kid: str = "k1", alg: str = "RS256", key: Any = None, **overrides: Any) -> str:
        now = int(time.time())
        claims = {"iss": self.published_issuer, "aud": RESOURCE, "sub": "user1", "iat": now, "exp": now + 300}
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, key or self.keys[kid], algorithm=alg, headers={"kid": kid})


def _settings(**env: str):
    base = {"MCP_OAUTH_ISSUER": ISSUER, "MCP_OAUTH_RESOURCE_URL": RESOURCE}
    base.update(env)
    return load_oauth_settings(base)


async def _inner(scope, receive, send) -> None:
    claims = (scope.get("state") or {}).get("oauth_claims")
    body = json.dumps({"sub": claims.get("sub") if claims else None}).encode()
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": body})


class TestOAuthSettings(unittest.TestCase):
    def test_not_configured(self) -> None:
        self.assertIsNone(load_oauth_settings({}))

    def test_defaults(self) -> None:
        s = _settings()
        self.assertEqual(s.audiences, (RESOURCE,))
        self.assertEqual(s.resource_metadata_url, "https://mcp.example.com/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(
            s.metadata_paths,
            {"/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"},
        )
        self.assertEqual(s.resource_metadata()["authorization_servers"], [ISSUER])

    def test_resource_url_required(self) -> None:
        with self.assertRaises(oauth_mod.OAuthConfigError):
            load_oauth_settings({"MCP_OAUTH_ISSUER": ISSUER})

    def test_https_required_except_localhost(self) -> None:
        with self.assertRaises(oauth_mod.OAuthConfigError):
            _settings(MCP_OAUTH_ISSUER="http://idp.example.com")
        self.assertIsNotNone(_settings(MCP_OAUTH_ISSUER="http://localhost:9000", MCP_OAUTH_RESOURCE_URL="http://127.0.0.1:8000/mcp"))

    def test_unsafe_algorithms_rejected(self) -> None:
        for alg in ("HS256", "none", "FOO"):
            with self.assertRaises(oauth_mod.OAuthConfigError):
                _settings(MCP_OAUTH_ALGORITHMS=f"RS256,{alg}")

    def test_orphan_settings_without_issuer(self) -> None:
        with self.assertRaises(oauth_mod.OAuthConfigError):
            load_oauth_settings({"MCP_OAUTH_RESOURCE_URL": RESOURCE})

    def test_scopes_and_audiences_parsed(self) -> None:
        s = _settings(MCP_OAUTH_AUDIENCE="a, b", MCP_OAUTH_REQUIRED_SCOPES="mcp:read mcp:write")
        self.assertEqual(s.audiences, ("a", "b"))
        self.assertEqual(s.required_scopes, ("mcp:read", "mcp:write"))
        self.assertEqual(s.resource_metadata()["scopes_supported"], ["mcp:read", "mcp:write"])

    def test_auth_settings_oauth_only_is_enough(self) -> None:
        a = load_auth_settings({"MCP_OAUTH_ISSUER": ISSUER, "MCP_OAUTH_RESOURCE_URL": RESOURCE})
        self.assertTrue(a.enabled)
        self.assertEqual(a.tokens, ())

    def test_auth_settings_both(self) -> None:
        a = load_auth_settings({"MCP_AUTH_TOKEN": STATIC, "MCP_OAUTH_ISSUER": ISSUER, "MCP_OAUTH_RESOURCE_URL": RESOURCE})
        self.assertEqual(a.tokens, (STATIC,))
        self.assertIsNotNone(a.oauth)

    def test_disabled_conflicts_with_oauth(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_DISABLED": "true", "MCP_OAUTH_ISSUER": ISSUER, "MCP_OAUTH_RESOURCE_URL": RESOURCE})

    def test_bad_oauth_config_surfaces_as_auth_error(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_OAUTH_ISSUER": ISSUER})


class OAuthMiddlewareCase(unittest.IsolatedAsyncioTestCase):
    idp_kwargs: dict[str, Any] = {}
    env: dict[str, str] = {}
    static: tuple[str, ...] = (STATIC,)

    async def asyncSetUp(self) -> None:
        self.idp = FakeIdP(**self.idp_kwargs)
        settings = _settings(MCP_OAUTH_ISSUER=self.idp.issuer, **self.env)
        self.validator = OAuthValidator(settings, transport=httpx.MockTransport(self.idp.handler))
        app = BearerAuthMiddleware(_inner, self.static, self.validator)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.validator.aclose()

    async def call(self, token: str | None, path: str = "/mcp") -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return await self.client.post(path, headers=headers)


class TestOAuthMiddleware(OAuthMiddlewareCase):
    async def test_metadata_served_without_auth(self) -> None:
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            r = await self.client.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["resource"], RESOURCE)
            self.assertEqual(r.json()["authorization_servers"], [ISSUER])
        self.assertEqual((await self.client.post("/.well-known/oauth-protected-resource")).status_code, 405)

    async def test_missing_token_challenge_points_to_metadata(self) -> None:
        r = await self.call(None)
        self.assertEqual(r.status_code, 401)
        self.assertIn(
            'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"',
            r.headers["www-authenticate"],
        )

    async def test_valid_token(self) -> None:
        r = await self.call(self.idp.token())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["sub"], "user1")

    async def test_static_token_still_works(self) -> None:
        r = await self.call(STATIC)
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["sub"])
        self.assertEqual(self.idp.jwks_fetches, 0)

    async def test_random_non_jwt_rejected_without_network(self) -> None:
        r = await self.call("x" * 40)
        self.assertEqual(r.status_code, 401)
        self.assertIn('error="invalid_token"', r.headers["www-authenticate"])
        self.assertEqual(self.idp.jwks_fetches, 0)

    async def test_expired(self) -> None:
        r = await self.call(self.idp.token(exp=int(time.time()) - 3600))
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["message"], "Token expired")

    async def test_not_yet_valid(self) -> None:
        r = await self.call(self.idp.token(nbf=int(time.time()) + 3600))
        self.assertEqual(r.status_code, 401)

    async def test_missing_exp(self) -> None:
        self.assertEqual((await self.call(self.idp.token(exp=None))).status_code, 401)

    async def test_wrong_audience(self) -> None:
        r = await self.call(self.idp.token(aud="some-other-app"))
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["message"], "Token audience not accepted")

    async def test_wrong_issuer(self) -> None:
        r = await self.call(self.idp.token(iss="https://evil.example.com"))
        self.assertEqual(r.status_code, 401)

    async def test_forged_signature_same_kid(self) -> None:
        r = await self.call(self.idp.token(key=_rsa()))
        self.assertEqual(r.status_code, 401)

    async def test_alg_none(self) -> None:
        now = int(time.time())
        tok = jwt.encode({"iss": ISSUER, "aud": RESOURCE, "exp": now + 60}, None, algorithm="none",
                         headers={"kid": "k1"})
        self.assertEqual((await self.call(tok)).status_code, 401)

    async def test_hs256_key_confusion(self) -> None:
        pem = self.idp.keys["k1"].public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": RESOURCE, "exp": now + 60}
        with mock.patch("jwt.algorithms.HMACAlgorithm.prepare_key", lambda self, k: k):
            tok = jwt.encode(claims, pem, algorithm="HS256", headers={"kid": "k1"})
        self.assertEqual((await self.call(tok)).status_code, 401)

    async def test_key_rotation_picked_up(self) -> None:
        self.assertEqual((await self.call(self.idp.token())).status_code, 200)
        self.idp.keys["k2"] = _rsa()
        with mock.patch.object(oauth_mod, "JWKS_MIN_REFRESH_SECONDS", 0):
            r = await self.call(self.idp.token(kid="k2"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.idp.jwks_fetches, 2)

    async def test_unknown_kid_refetch_is_rate_limited(self) -> None:
        self.assertEqual((await self.call(self.idp.token())).status_code, 200)
        for i in range(5):
            bogus = jwt.encode({"iss": ISSUER, "aud": RESOURCE, "exp": int(time.time()) + 60},
                               _rsa(), algorithm="RS256", headers={"kid": f"bogus{i}"})
            self.assertEqual((await self.call(bogus)).status_code, 401)
        self.assertEqual(self.idp.jwks_fetches, 1)

    async def test_ec_key(self) -> None:
        self.idp.keys["ec1"] = ec.generate_private_key(ec.SECP256R1())
        with mock.patch.object(oauth_mod, "JWKS_MIN_REFRESH_SECONDS", 0):
            r = await self.call(self.idp.token(kid="ec1", alg="ES256"))
        self.assertEqual(r.status_code, 200)

    async def test_idp_unreachable(self) -> None:
        self.idp.down = True
        r = await self.call(self.idp.token())
        self.assertEqual(r.status_code, 503)

    async def test_idp_outage_after_keys_cached(self) -> None:
        self.assertEqual((await self.call(self.idp.token())).status_code, 200)
        self.idp.down = True
        with mock.patch.object(oauth_mod, "JWKS_TTL_SECONDS", 0):
            self.assertEqual((await self.call(self.idp.token())).status_code, 200)

    async def test_issuer_mismatch_in_discovery(self) -> None:
        self.idp.published_issuer = "https://evil.example.com"
        r = await self.call(self.idp.token())
        self.assertEqual(r.status_code, 503)


class TestRequiredScopes(OAuthMiddlewareCase):
    env = {"MCP_OAUTH_REQUIRED_SCOPES": "mcp:tools"}

    async def test_missing_scope_is_403(self) -> None:
        r = await self.call(self.idp.token(scope="openid profile"))
        self.assertEqual(r.status_code, 403)
        self.assertIn('error="insufficient_scope"', r.headers["www-authenticate"])
        self.assertIn('scope="mcp:tools"', r.headers["www-authenticate"])

    async def test_scope_string(self) -> None:
        self.assertEqual((await self.call(self.idp.token(scope="openid mcp:tools"))).status_code, 200)

    async def test_scp_list(self) -> None:
        self.assertEqual((await self.call(self.idp.token(scp=["mcp:tools"]))).status_code, 200)


class TestOAuthOnlyAndTrailingSlashIssuer(OAuthMiddlewareCase):
    """Authentik-style issuer with a trailing slash; no static token configured."""

    idp_kwargs = {"issuer": ISSUER + "/"}
    static = ()

    async def test_valid(self) -> None:
        self.assertEqual((await self.call(self.idp.token())).status_code, 200)

    async def test_static_value_not_accepted(self) -> None:
        self.assertEqual((await self.call(STATIC)).status_code, 401)


class TestRFC8414Fallback(OAuthMiddlewareCase):
    idp_kwargs = {"oidc": False}

    async def test_valid_via_oauth_metadata(self) -> None:
        self.assertEqual((await self.call(self.idp.token())).status_code, 200)


class TestCustomAudience(OAuthMiddlewareCase):
    env = {"MCP_OAUTH_AUDIENCE": "watchtower-mcp"}

    async def test_custom_audience(self) -> None:
        self.assertEqual((await self.call(self.idp.token(aud="watchtower-mcp"))).status_code, 200)
        self.assertEqual((await self.call(self.idp.token())).status_code, 401)

    async def test_aud_list(self) -> None:
        self.assertEqual((await self.call(self.idp.token(aud=["other", "watchtower-mcp"]))).status_code, 200)


if __name__ == "__main__":
    unittest.main()
