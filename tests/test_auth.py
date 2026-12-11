"""Tests for HTTP bearer-token authentication."""

from __future__ import annotations

import os
import tempfile
import unittest

import httpx

from watchtower3d_mcp.auth import (
    AuthConfigError,
    BearerAuthMiddleware,
    load_auth_settings,
)

TOKEN = "a" * 32
OTHER = "b" * 32


class TestLoadAuthSettings(unittest.TestCase):
    def test_missing_token_refuses(self) -> None:
        with self.assertRaises(AuthConfigError) as ctx:
            load_auth_settings({})
        self.assertIn("openssl rand -hex 32", str(ctx.exception))

    def test_token(self) -> None:
        self.assertEqual(load_auth_settings({"MCP_AUTH_TOKEN": TOKEN}).tokens, (TOKEN,))

    def test_multiple_tokens_for_rotation(self) -> None:
        s = load_auth_settings({"MCP_AUTH_TOKEN": f" {TOKEN} , {OTHER} "})
        self.assertEqual(s.tokens, (TOKEN, OTHER))

    def test_short_token_rejected(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_TOKEN": "short"})

    def test_placeholder_rejected(self) -> None:
        for placeholder in ("CHANGE_ME_generated_token", "change_me_to_output_of_openssl_rand_hex_32"):
            with self.assertRaises(AuthConfigError) as ctx:
                load_auth_settings({"MCP_AUTH_TOKEN": placeholder})
            self.assertIn("placeholder", str(ctx.exception))

    def test_blank_token_rejected(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_TOKEN": " , "})

    def test_token_file(self) -> None:
        with tempfile.NamedTemporaryFile("w", delete=False) as fh:
            fh.write(TOKEN + "\n")
        try:
            s = load_auth_settings({"MCP_AUTH_TOKEN_FILE": fh.name})
            self.assertEqual(s.tokens, (TOKEN,))
        finally:
            os.unlink(fh.name)

    def test_unreadable_token_file(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_TOKEN_FILE": "/nonexistent/token"})

    def test_token_and_file_conflict(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_TOKEN": TOKEN, "MCP_AUTH_TOKEN_FILE": "/x"})

    def test_disabled(self) -> None:
        self.assertFalse(load_auth_settings({"MCP_AUTH_DISABLED": "true"}).enabled)

    def test_disabled_with_token_conflict(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_DISABLED": "true", "MCP_AUTH_TOKEN": TOKEN})

    def test_disabled_false_still_requires_token(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_DISABLED": "false"})

    def test_disabled_invalid_value(self) -> None:
        with self.assertRaises(AuthConfigError):
            load_auth_settings({"MCP_AUTH_DISABLED": "maybe"})


async def _inner_app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        await receive()
        await send({"type": "lifespan.startup.complete"})
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


class TestBearerAuthMiddleware(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        app = BearerAuthMiddleware(_inner_app, (TOKEN, OTHER))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_no_header(self) -> None:
        r = await self.client.post("/mcp")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers["www-authenticate"], 'Bearer realm="watchtower3d-mcp"')

    async def test_wrong_token(self) -> None:
        r = await self.client.post("/mcp", headers={"Authorization": "Bearer " + "c" * 32})
        self.assertEqual(r.status_code, 401)

    async def test_wrong_scheme(self) -> None:
        r = await self.client.post("/mcp", headers={"Authorization": f"Basic {TOKEN}"})
        self.assertEqual(r.status_code, 401)

    async def test_prefix_of_token_rejected(self) -> None:
        r = await self.client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN[:-1]}"})
        self.assertEqual(r.status_code, 401)

    async def test_valid_token(self) -> None:
        r = await self.client.post("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.text, "ok")

    async def test_second_token_and_case_insensitive_scheme(self) -> None:
        r = await self.client.get("/sse", headers={"Authorization": f"bearer {OTHER}"})
        self.assertEqual(r.status_code, 200)

    async def test_lifespan_passes_through(self) -> None:
        app = BearerAuthMiddleware(_inner_app, (TOKEN,))
        sent: list[dict] = []

        async def receive():
            return {"type": "lifespan.startup"}

        async def send(msg):
            sent.append(msg)

        await app({"type": "lifespan"}, receive, send)
        self.assertEqual(sent, [{"type": "lifespan.startup.complete"}])


if __name__ == "__main__":
    unittest.main()
