"""Comprehensive unit tests for watchtower3d-mcp covering all 23 endpoints."""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

import httpx

from watchtower3d_mcp.client import WatchtowerAPIError, WatchtowerClient
from watchtower3d_mcp.config import WatchtowerConfig, WatchtowerConfigError, normalize_base_url
from watchtower3d_mcp.handlers import WatchtowerHandlers
from watchtower3d_mcp.models import WatchtowerValidationError


def _json_response(
    status_code: int,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    merged = {"Content-Type": "application/json"}
    if headers:
        merged.update(headers)
    return httpx.Response(status_code=status_code, json=body, headers=merged)


class TestConfig(unittest.TestCase):
    def test_normalize_base_url(self) -> None:
        self.assertEqual(
            normalize_base_url("http://192.168.1.50:8080/"),
            "http://192.168.1.50:8080/api/public/v1",
        )
        self.assertEqual(
            normalize_base_url("https://wt.local/api/public/v1/"),
            "https://wt.local/api/public/v1",
        )

    def test_invalid_url_raises(self) -> None:
        with self.assertRaises(WatchtowerConfigError):
            normalize_base_url("192.168.1.50:8080")


class TestAllEndpoints(unittest.IsolatedAsyncioTestCase):
    def _make_handlers(
        self,
        handler_fn,
        *,
        api_key: str | None = "wt_0123456789abcdef0123456789abcdef",
        auth_mode: str = "bearer",
    ) -> tuple[WatchtowerClient, WatchtowerHandlers]:
        config = WatchtowerConfig(
            base_url="http://watchtower.local:8080",
            api_key=api_key,
            auth_mode=auth_mode,  # type: ignore[arg-type]
        )
        client = WatchtowerClient(config, transport=httpx.MockTransport(handler_fn))
        return client, WatchtowerHandlers(client)

    async def test_ping_and_rate_limit_headers(self) -> None:
        captured: dict[str, Any] = {}

        def mock(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            return _json_response(
                200,
                {"success": True, "data": {"api_version": "v1", "pong": True}},
                headers={"RateLimit-Limit": "30", "RateLimit-Remaining": "29"},
            )

        client, handlers = self._make_handlers(mock)
        async with client:
            res = await handlers.ping()
        self.assertEqual(captured["url"], "http://watchtower.local:8080/api/public/v1/ping")
        self.assertEqual(captured["auth"], "Bearer wt_0123456789abcdef0123456789abcdef")
        self.assertEqual(res["data"], {"api_version": "v1", "pong": True})
        self.assertEqual(res["rate_limit"], {"limit": 30, "remaining": 29})

    async def test_x_api_key_auth_and_keyless_openapi(self) -> None:
        seen_headers: list[dict[str, str]] = []

        def mock(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            return _json_response(200, {"success": True, "data": {"openapi": "3.1.0"}})

        client, handlers = self._make_handlers(mock, api_key=None, auth_mode="x-api-key")
        async with client:
            spec = await handlers.get_openapi_spec()
            self.assertEqual(spec["data"]["openapi"], "3.1.0")
            with self.assertRaises(WatchtowerConfigError):
                await handlers.ping()
        self.assertNotIn("x-api-key", seen_headers[0])

    async def test_printers_and_commands(self) -> None:
        calls: list[tuple[str, str, Any]] = []

        def mock(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode()) if request.content else None
            calls.append((request.method, request.url.raw_path.decode(), body))
            if request.url.path.endswith("/printers"):
                return _json_response(200, {"success": True, "data": {"printers": [{"name": "Bambu X1C"}]}})
            if request.url.path.endswith("/commands"):
                return _json_response(
                    200,
                    {"success": True, "data": {"printer": "Bambu X1C", "command": body["command"], "accepted": True, "no_op": False}},
                )
            return _json_response(200, {"success": True, "data": {"name": "Bambu X1C", "state": "Idle"}})

        client, handlers = self._make_handlers(mock)
        async with client:
            await handlers.list_printers()
            await handlers.get_printer("Bambu X1C")
            await handlers.printer_command("Bambu X1C", "lights_on")
            await handlers.printer_command(
                "Bambu X1C",
                "set_temp",
                args={"target": "nozzle", "temp": 215, "tool": 0},
                confirm=True,
            )
            await handlers.printer_command(
                "Bambu X1C", "emergency_stop", confirm=True, force=True
            )

            # Validation guards
            with self.assertRaises(WatchtowerValidationError):
                await handlers.printer_command("Bambu X1C", "cancel")  # missing confirm=True
            with self.assertRaises(WatchtowerValidationError):
                await handlers.printer_command("Bambu X1C", "emergency_stop", confirm=True)  # missing force=True
            with self.assertRaises(WatchtowerValidationError):
                await handlers.printer_command("Bambu X1C", "pause", force=True)  # force not allowed
            with self.assertRaises(WatchtowerValidationError):
                await handlers.printer_command("Bambu X1C", "set_temp", args={"target": "bed", "temp": 150}, confirm=True)
            with self.assertRaises(WatchtowerValidationError):
                await handlers.printer_command("Bambu X1C", "jog", args={"axis": "x", "distance": 0}, confirm=True)

        self.assertEqual(calls[1][1], "/api/public/v1/printers/Bambu%20X1C")
        self.assertEqual(calls[3][2], {"command": "set_temp", "args": {"target": "nozzle", "temp": 215, "tool": 0}, "confirm": True})
        self.assertEqual(calls[4][2], {"command": "emergency_stop", "confirm": True, "force": True})

    async def test_files_list_and_upload(self) -> None:
        uploaded: list[bytes] = []

        def mock(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return _json_response(200, {"success": True, "data": {"files": [{"uuid": "abc", "name": "benchy.3mf", "filename": "benchy.3mf", "size": 12}]}})
            uploaded.append(request.content)
            return _json_response(201, {"success": True, "data": {"uuid": "u-123", "filename": "benchy.gcode"}})

        client, handlers = self._make_handlers(mock)
        async with client:
            listed = await handlers.list_files()
            self.assertEqual(len(listed["data"]["files"]), 1)

            # Upload via base64
            b64 = base64.b64encode(b"G28\nG1 X10\n").decode()
            res1 = await handlers.upload_file(filename="benchy.gcode", content_base64=b64)
            self.assertEqual(res1["data"]["uuid"], "u-123")

            # Upload via local file_path
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "part.3mf"
                p.write_bytes(b"PK\x03\x04fake3mf")
                res2 = await handlers.upload_file(file_path=str(p))
                self.assertEqual(res2["data"]["uuid"], "u-123")

            # Invalid extension rejected
            with self.assertRaises(WatchtowerValidationError):
                await handlers.upload_file(filename="evil.exe", content_base64=b64)

        self.assertEqual(len(uploaded), 2)

    async def test_jobs_lifecycle(self) -> None:
        paths: list[tuple[str, str]] = []

        def mock(request: httpx.Request) -> httpx.Response:
            paths.append((request.method, request.url.path))
            if request.url.path.endswith("/jobs"):
                return _json_response(202, {"success": True, "data": {"job_ids": [42], "requested": 1, "submitted": 1, "partial_error": None}})
            return _json_response(200, {"success": True, "data": {"id": 42, "status": "printing"}})

        client, handlers = self._make_handlers(mock)
        async with client:
            res = await handlers.submit_job(file_ref="uuid-1", quantity=2, priority=80)
            self.assertEqual(res["data"]["job_ids"], [42])
            await handlers.get_job(42)
            await handlers.pause_job(42)
            await handlers.resume_job(42)
            await handlers.cancel_job(42)

            with self.assertRaises(WatchtowerValidationError):
                await handlers.submit_job(file_ref="uuid-1", sku="SKU-1")
            with self.assertRaises(WatchtowerValidationError):
                await handlers.submit_job()

        self.assertEqual(
            paths,
            [
                ("POST", "/api/public/v1/jobs"),
                ("GET", "/api/public/v1/jobs/42"),
                ("POST", "/api/public/v1/jobs/42/pause"),
                ("POST", "/api/public/v1/jobs/42/resume"),
                ("POST", "/api/public/v1/jobs/42/cancel"),
            ],
        )

    async def test_spools_endpoints_and_patch_clearing(self) -> None:
        bodies: list[Any] = []
        queries: list[str] = []

        def mock(request: httpx.Request) -> httpx.Response:
            queries.append(str(request.url.query))
            bodies.append(json.loads(request.content.decode()) if request.content else None)
            if request.method == "POST" and request.url.path.endswith("/spools"):
                return _json_response(201, {"success": True, "data": {"spool_ids": [7]}})
            return _json_response(200, {"success": True, "data": {"spool": {"id": 7}}})

        client, handlers = self._make_handlers(mock)
        async with client:
            await handlers.list_spools(status="available", material_type="PLA", scanned_uid="04:A1:B2:C3")
            await handlers.get_spool(7)
            await handlers.add_spool(material_type="PLA", color="Black", tare_weight=210.0)
            await handlers.update_spool(7, gross_weight=950.0, clear_integration_tag_uid=True)
            await handlers.record_spool_usage(7, amount_grams=45.5, job_id=42, notes="Benchy")

            with self.assertRaises(WatchtowerValidationError):
                await handlers.update_spool(7, gross_weight=950.0, remaining_weight=740.0)
            with self.assertRaises(WatchtowerValidationError):
                await handlers.update_spool(7)  # empty patch
            with self.assertRaises(WatchtowerValidationError):
                await handlers.add_spool(
                    material_type="PLA", color="Red", quantity=2, integration_tag_uid="TAG1"
                )

        self.assertIn("scanned_uid=04%3AA1%3AB2%3AC3", queries[0])
        self.assertEqual(bodies[3], {"gross_weight": 950.0, "integration_tag_uid": None})
        self.assertEqual(bodies[4], {"amount_grams": 45.5, "job_id": 42, "notes": "Benchy"})

    async def test_orders_and_webhooks(self) -> None:
        calls: list[tuple[str, str]] = []

        def mock(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.method == "POST" and request.url.path.endswith("/orders"):
                return _json_response(201, {"success": True, "data": {"id": "ord-uuid-1"}})
            if request.method == "POST" and request.url.path.endswith("/webhooks"):
                return _json_response(201, {"success": True, "data": {"id": "wh-1", "secret_once": "sec"}})
            return _json_response(200, {"success": True, "data": {}})

        client, handlers = self._make_handlers(mock)
        async with client:
            await handlers.create_order(
                external_order_id="ERP-2026-001",
                customer_name="Jane Maker",
                currency="USD",
                items=[{"sku": "WIDGET-BLK", "quantity": 2, "unit_price": 14.5}],
                shipping_address={"name": "Jane Maker", "city": "Charlotte", "state": "NC"},
            )
            await handlers.get_order("ord-uuid-1")
            await handlers.get_order_fulfillment("ord-uuid-1")
            await handlers.list_webhooks()
            await handlers.create_webhook(
                url="http://192.168.1.10:9000/hook",
                events=["queue.job_completed", "alarm.raised"],
            )
            await handlers.delete_webhook("wh-1")

            with self.assertRaises(WatchtowerValidationError):
                await handlers.create_webhook(url="http://192.168.1.10/hook", events=["queue.*"])
            with self.assertRaises(WatchtowerValidationError):
                await handlers.create_order(
                    external_order_id="BAD ID WITH SPACES",
                    customer_name="Jane",
                    items=[{"sku": "A", "quantity": 1}],
                )

        self.assertEqual(
            calls,
            [
                ("POST", "/api/public/v1/orders"),
                ("GET", "/api/public/v1/orders/ord-uuid-1"),
                ("GET", "/api/public/v1/orders/ord-uuid-1/fulfillment"),
                ("GET", "/api/public/v1/webhooks"),
                ("POST", "/api/public/v1/webhooks"),
                ("DELETE", "/api/public/v1/webhooks/wh-1"),
            ],
        )

    async def test_error_formatting_and_429_retry_after(self) -> None:
        def mock(_request: httpx.Request) -> httpx.Response:
            return _json_response(
                429,
                {"success": False, "error": "Cooldown active", "error_code": "RATE_LIMITED"},
                headers={"RateLimit-Limit": "5", "RateLimit-Remaining": "0", "Retry-After": "8"},
            )

        client, handlers = self._make_handlers(mock)
        async with client:
            with self.assertRaises(WatchtowerAPIError) as ctx:
                await handlers.cancel_job(99)
        err = ctx.exception
        self.assertEqual(err.status_code, 429)
        self.assertEqual(err.error_code, "RATE_LIMITED")
        self.assertEqual(err.rate_limit.retry_after, 8)  # type: ignore[union-attr]
        self.assertIn("Retry-After: 8s", str(err))


class TestServerRegistration(unittest.TestCase):
    def test_fastmcp_registers_all_23_tools_5_resources_3_prompts(self) -> None:
        """Verify server.py imports cleanly and registers every tool, resource, and prompt."""
        # Provide lightweight stub for mcp if not installed in the test environment
        created_stubs = False
        if "mcp" not in sys.modules:
            created_stubs = True
            mcp_mod = types.ModuleType("mcp")
            mcp_server_mod = types.ModuleType("mcp.server")
            mcp_fastmcp_mod = types.ModuleType("mcp.server.fastmcp")
            mcp_types_mod = types.ModuleType("mcp.types")

            class _ToolAnnotations:
                def __init__(self, **kwargs: Any) -> None:
                    self.kwargs = kwargs

            class _Context:
                pass

            class _FastMCP:
                def __init__(self, **kwargs: Any) -> None:
                    self.kwargs = kwargs
                    self.tools: list[str] = []
                    self.resources: list[str] = []
                    self.prompts: list[str] = []

                def tool(self, **kwargs: Any):
                    def decorator(fn):
                        self.tools.append(fn.__name__)
                        return fn
                    return decorator

                def resource(self, uri: str, **kwargs: Any):
                    def decorator(fn):
                        self.resources.append(uri)
                        return fn
                    return decorator

                def prompt(self, **kwargs: Any):
                    def decorator(fn):
                        self.prompts.append(fn.__name__)
                        return fn
                    return decorator

            mcp_types_mod.ToolAnnotations = _ToolAnnotations  # type: ignore[attr-defined]
            mcp_fastmcp_mod.FastMCP = _FastMCP  # type: ignore[attr-defined]
            mcp_fastmcp_mod.Context = _Context  # type: ignore[attr-defined]
            sys.modules["mcp"] = mcp_mod
            sys.modules["mcp.server"] = mcp_server_mod
            sys.modules["mcp.server.fastmcp"] = mcp_fastmcp_mod
            sys.modules["mcp.types"] = mcp_types_mod

        try:
            from watchtower3d_mcp.server import create_server

            server = create_server(WatchtowerConfig(base_url="http://localhost:8080", api_key="wt_test"))
            self.assertEqual(len(server.tools), 23)
            self.assertEqual(len(server.resources), 5)
            self.assertEqual(len(server.prompts), 3)
        finally:
            if created_stubs:
                for mod in ("mcp", "mcp.server", "mcp.server.fastmcp", "mcp.types", "watchtower3d_mcp.server"):
                    sys.modules.pop(mod, None)


if __name__ == "__main__":
    unittest.main()
