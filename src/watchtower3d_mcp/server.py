"""MCPServer wiring for Watchtower 3D Public API v1.8.0."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .auth import AuthConfigError, AuthSettings, BearerAuthMiddleware, load_auth_settings
from .oauth import OAuthValidator
from .client import WatchtowerClient
from .config import WatchtowerConfig
from .handlers import WatchtowerHandlers
from .models import EventName, OrderItemInput, PrinterCommand, ShippingAddressInput

logger = logging.getLogger("watchtower3d_mcp")

SERVER_INSTRUCTIONS = """\
Watchtower 3D MCP Server (Public API v1.8.0).

Safety & API semantics:
- Scopes are read < submit < control; every key is bounded by its owner's role, printer entitlements, and license cap.
- Prefer job-scoped controls (cancel_job, pause_job, resume_job) over printer_command when you have a live job_id — they enforce STALE_JOB protection and need no confirm flag.
- Tier-C printer_command verbs (cancel, set_temp, jog, home, power_on, power_off, emergency_stop) require confirm=True and have a 10s per-printer-per-verb cooldown.
- emergency_stop (admin-only) requires BOTH confirm=True AND force=True. power_off while printing requires admin-only force=True.
- Always check printer status with get_printer / list_printers before issuing destructive or motion/thermal commands.
- Watchtower rate limits: reads 120/min (burst 30), writes 30/min (burst 10), control 10/min (burst 5). Honor Retry-After on HTTP 429.
"""

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
WRITE_NON_DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)
WRITE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
DESTRUCTIVE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=False,
)


@dataclass
class AppContext:
    """Lifespan state shared across MCP tool and resource invocations."""

    client: WatchtowerClient
    handlers: WatchtowerHandlers


def create_server(config: WatchtowerConfig | None = None) -> MCPServer:
    """Create and configure the Watchtower 3D MCP server instance."""

    # mcp 2.x does not inject Context into static (non-templated) resources, so the
    # lifespan state is also kept here for those handlers. The lifespan runs once per
    # server process (stdio, and the streamable-HTTP session manager).
    shared: dict[str, AppContext] = {}

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[AppContext]:
        resolved_config = config or WatchtowerConfig.from_env()
        client = WatchtowerClient(resolved_config)
        app_ctx = AppContext(client=client, handlers=WatchtowerHandlers(client))
        shared["app"] = app_ctx
        try:
            yield app_ctx
        finally:
            shared.pop("app", None)
            await client.aclose()

    mcp = MCPServer(
        name="watchtower3d",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        lifespan=lifespan,
    )

    def _handlers(ctx: Context) -> WatchtowerHandlers:
        app_ctx: AppContext = ctx.request_context.lifespan_context
        return app_ctx.handlers

    def _shared_handlers() -> WatchtowerHandlers:
        app_ctx = shared.get("app")
        if app_ctx is None:
            raise RuntimeError("Watchtower client is not initialized (server lifespan not running).")
        return app_ctx.handlers

    # ==================================================================
    # System / Connectivity
    # ==================================================================
    @mcp.tool(annotations=READ_ONLY)
    async def ping(ctx: Context) -> dict[str, Any]:
        """Verify API key validity and Watchtower connectivity (GET /ping, 'read' scope)."""
        return await _handlers(ctx).ping()

    @mcp.tool(annotations=READ_ONLY)
    async def get_openapi_spec(ctx: Context) -> dict[str, Any]:
        """Fetch the live OpenAPI 3.1 contract from the Watchtower instance (GET /openapi.json, key-less)."""
        return await _handlers(ctx).get_openapi_spec()

    # ==================================================================
    # Printers & Control
    # ==================================================================
    @mcp.tool(annotations=READ_ONLY)
    async def list_printers(ctx: Context) -> dict[str, Any]:
        """List status of every visible printer sorted by name (GET /printers, 'read' scope).

        Includes state, online/busy/ready flags, active job, progress, temperatures, layers,
        eta_minutes, and Bambu multi-hotend/nozzle-rack data. Telemetry fields are null when offline.
        """
        return await _handlers(ctx).list_printers()

    @mcp.tool(annotations=READ_ONLY)
    async def get_printer(printer_name: str, ctx: Context) -> dict[str, Any]:
        """Get live status for a single printer by exact name (GET /printers/{printer_name}, 'read' scope)."""
        return await _handlers(ctx).get_printer(printer_name)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def printer_command(
        printer_name: str,
        command: PrinterCommand,
        ctx: Context,
        args: dict[str, Any] | None = None,
        confirm: bool | None = None,
        force: bool | None = None,
    ) -> dict[str, Any]:
        """Execute a unified control verb on a printer (POST /printers/{printer_name}/commands, 'control' scope).

        Verbs:
        - Standard: lights_on, lights_off, set_ready, clear_ready, pause, resume (pause/resume are idempotent).
        - Tier-C (require confirm=True, 10s per-printer-per-verb cooldown):
          cancel, set_temp, jog, home, power_on, power_off, emergency_stop.
        - Admin-only force=True: required for power_off while printing, and ALWAYS required (with confirm=True) for emergency_stop.
        - Verb args:
          * set_temp: {"target": "nozzle"|"bed"|"chamber", "temp": number, "tool"?: 0..3}
            (bounds: nozzle 0..300, bed 0..120, chamber 0..60 C)
          * jog: {"axis": "x"|"y"|"z", "distance": signed mm where 0 < |distance| <= 100}
          * home: {"axes"?: "all"|"x"|"y"|"z"}
        """
        return await _handlers(ctx).printer_command(
            printer_name=printer_name,
            command=command,
            args=args,
            confirm=confirm,
            force=force,
        )

    # ==================================================================
    # Library Files
    # ==================================================================
    @mcp.tool(annotations=READ_ONLY)
    async def list_files(ctx: Context) -> dict[str, Any]:
        """List printable library files with their uuid, filename, and size (GET /files, 'read' scope)."""
        return await _handlers(ctx).list_files()

    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def upload_file(
        ctx: Context,
        file_path: str | None = None,
        filename: str | None = None,
        content_base64: str | None = None,
    ) -> dict[str, Any]:
        """Upload a .gcode, .3mf, or .bgcode file to the Watchtower library (POST /files, 'submit' scope).

        Provide EITHER file_path (local path on disk) OR content_base64 + filename.
        Returns the stored file's uuid to pass as file_ref in submit_job.
        """
        return await _handlers(ctx).upload_file(
            file_path=file_path,
            filename=filename,
            content_base64=content_base64,
        )

    # ==================================================================
    # Print Jobs
    # ==================================================================
    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def submit_job(
        ctx: Context,
        file_ref: str | None = None,
        sku: str | None = None,
        job_name: str | None = None,
        preferred_printer: str | None = None,
        priority: int | None = None,
        quantity: int = 1,
    ) -> dict[str, Any]:
        """Queue one or more print jobs by library file UUID or enabled SKU (POST /jobs, 'submit' scope).

        Provide exactly ONE of file_ref (UUID from list_files/upload_file) or sku, never both.
        preferred_printer is a routing hint, not a hard command. quantity: 1..100, priority: 1..100.
        """
        return await _handlers(ctx).submit_job(
            file_ref=file_ref,
            sku=sku,
            job_name=job_name,
            preferred_printer=preferred_printer,
            priority=priority,
            quantity=quantity,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_job(job_id: int, ctx: Context) -> dict[str, Any]:
        """Get status, progress, timestamps, error message, and assigned printer for a job (GET /jobs/{job_id}, 'read' scope)."""
        return await _handlers(ctx).get_job(job_id)

    @mcp.tool(annotations=DESTRUCTIVE)
    async def cancel_job(job_id: int, ctx: Context) -> dict[str, Any]:
        """Cancel the currently live print job by job_id (POST /jobs/{job_id}/cancel, 'control' scope).

        Primary safe cancel form: no confirm flag needed; refuses with 409 STALE_JOB if job_id is not live.
        """
        return await _handlers(ctx).cancel_job(job_id)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    async def pause_job(job_id: int, ctx: Context) -> dict[str, Any]:
        """Pause the currently live print job by job_id (POST /jobs/{job_id}/pause, 'control' scope, idempotent)."""
        return await _handlers(ctx).pause_job(job_id)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    async def resume_job(job_id: int, ctx: Context) -> dict[str, Any]:
        """Resume a paused live print job by job_id (POST /jobs/{job_id}/resume, 'control' scope, idempotent)."""
        return await _handlers(ctx).resume_job(job_id)

    # ==================================================================
    # Filament Spools
    # ==================================================================
    @mcp.tool(annotations=READ_ONLY)
    async def list_spools(
        ctx: Context,
        status: str | None = None,
        material_type: str | None = None,
        qr_token: str | None = None,
        integration_tag_uid: str | None = None,
        scanned_uid: str | None = None,
    ) -> dict[str, Any]:
        """List filament spools and totals with optional combinable filters (GET /spools, 'read' scope).

        Filters: status (available|sealed|reserved|in_use|empty|scrapped), material_type (e.g. PLA),
        qr_token (exact sticker token), integration_tag_uid (exact tag), or scanned_uid (normalizes colons/hyphens/case
        and matches both integration_tag_uid and printer rfid_chip_uids including 4-byte Bambu prefixes).
        """
        return await _handlers(ctx).list_spools(
            status=status,
            material_type=material_type,
            qr_token=qr_token,
            integration_tag_uid=integration_tag_uid,
            scanned_uid=scanned_uid,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_spool(spool_id: int, ctx: Context) -> dict[str, Any]:
        """Get a single filament spool by integer id (GET /spools/{spool_id}, 'read' scope)."""
        return await _handlers(ctx).get_spool(spool_id)

    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def add_spool(
        material_type: str,
        color: str,
        ctx: Context,
        variant: str | None = None,
        color_hex: str | None = None,
        manufacturer: str | None = None,
        sku: str | None = None,
        initial_weight: float | None = None,
        remaining_weight: float | None = None,
        tare_weight: float | None = None,
        diameter: Literal[1.75, 2.85] | None = None,
        density: float | None = None,
        cost: float | None = None,
        location: str | None = None,
        status: Literal["available", "sealed"] | None = None,
        quantity: int | None = None,
        individual: bool | None = None,
        integration_tag_uid: str | None = None,
        purchase_date: str | None = None,
        expiry_date: str | None = None,
        last_dried: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Add one filament spool or a batch of identical spools (POST /spools, 'submit' scope).

        Dates use YYYY-MM-DD. Weights are in grams. Watchtower caps quantity at 500 per call.
        Returns the created spool_ids.
        """
        return await _handlers(ctx).add_spool(
            material_type=material_type,
            color=color,
            variant=variant,
            color_hex=color_hex,
            manufacturer=manufacturer,
            sku=sku,
            initial_weight=initial_weight,
            remaining_weight=remaining_weight,
            tare_weight=tare_weight,
            diameter=diameter,
            density=density,
            cost=cost,
            location=location,
            status=status,
            quantity=quantity,
            individual=individual,
            integration_tag_uid=integration_tag_uid,
            purchase_date=purchase_date,
            expiry_date=expiry_date,
            last_dried=last_dried,
            notes=notes,
        )

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    async def update_spool(
        spool_id: int,
        ctx: Context,
        material_type: str | None = None,
        color: str | None = None,
        variant: str | None = None,
        color_hex: str | None = None,
        manufacturer: str | None = None,
        sku: str | None = None,
        initial_weight: float | None = None,
        remaining_weight: float | None = None,
        gross_weight: float | None = None,
        tare_weight: float | None = None,
        clear_tare_weight: bool = False,
        diameter: Literal[1.75, 2.85] | None = None,
        density: float | None = None,
        cost: float | None = None,
        location: str | None = None,
        integration_tag_uid: str | None = None,
        clear_integration_tag_uid: bool = False,
        purchase_date: str | None = None,
        expiry_date: str | None = None,
        last_dried: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Partially update fields of a filament spool (PATCH /spools/{spool_id}, 'submit' scope).

        Use remaining_weight for an absolute net weight (no usage history) or gross_weight for a scale reading
        (server subtracts tare_weight; mutually exclusive with remaining_weight). Set clear_tare_weight=True
        or clear_integration_tag_uid=True to explicitly clear those fields, or last_dried="" to clear last_dried.
        On RFID spools, tag-owned identity fields are returned in ignored_fields.
        """
        return await _handlers(ctx).update_spool(
            spool_id=spool_id,
            material_type=material_type,
            color=color,
            variant=variant,
            color_hex=color_hex,
            manufacturer=manufacturer,
            sku=sku,
            initial_weight=initial_weight,
            remaining_weight=remaining_weight,
            gross_weight=gross_weight,
            tare_weight=tare_weight,
            clear_tare_weight=clear_tare_weight,
            diameter=diameter,
            density=density,
            cost=cost,
            location=location,
            integration_tag_uid=integration_tag_uid,
            clear_integration_tag_uid=clear_integration_tag_uid,
            purchase_date=purchase_date,
            expiry_date=expiry_date,
            last_dried=last_dried,
            notes=notes,
        )

    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def record_spool_usage(
        spool_id: int,
        amount_grams: float,
        ctx: Context,
        job_id: int | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Deduct grams of filament used from a spool and log usage history (POST /spools/{spool_id}/usage, 'submit' scope)."""
        return await _handlers(ctx).record_spool_usage(
            spool_id=spool_id,
            amount_grams=amount_grams,
            job_id=job_id,
            notes=notes,
        )

    # ==================================================================
    # Orders
    # ==================================================================
    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def create_order(
        external_order_id: str,
        customer_name: str,
        items: list[OrderItemInput],
        ctx: Context,
        external_order_number: str | None = None,
        currency: str | None = None,
        total_amount: float | None = None,
        customer_email: str | None = None,
        customer_note: str | None = None,
        shipping_address: ShippingAddressInput | None = None,
        shipping_method: str | None = None,
        tags: str | None = None,
        placed_at: str | None = None,
    ) -> dict[str, Any]:
        """Create a Manual storefront order in Watchtower (POST /orders, 'submit' scope + Storefront feature).

        external_order_id is an idempotency key (retrying returns 409 DUPLICATE_ORDER with the existing order).
        Lines matching an enabled SKU mapping are automatically queued for printing.
        items: 1..100 lines, max 500 total units. customer_email and shipping_address are write-only.
        """
        return await _handlers(ctx).create_order(
            external_order_id=external_order_id,
            customer_name=customer_name,
            items=items,
            external_order_number=external_order_number,
            currency=currency,
            total_amount=total_amount,
            customer_email=customer_email,
            customer_note=customer_note,
            shipping_address=shipping_address,
            shipping_method=shipping_method,
            tags=tags,
            placed_at=placed_at,
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_order(order_id: str, ctx: Context) -> dict[str, Any]:
        """Get an order summary, items, display_status, and linked print jobs by UUID (GET /orders/{order_id}, 'read' scope)."""
        return await _handlers(ctx).get_order(order_id)

    @mcp.tool(annotations=READ_ONLY)
    async def get_order_fulfillment(order_id: str, ctx: Context) -> dict[str, Any]:
        """Get fulfillment readiness, carrier, tracking info, and per-item readiness (GET /orders/{order_id}/fulfillment, 'read' scope)."""
        return await _handlers(ctx).get_order_fulfillment(order_id)

    # ==================================================================
    # Webhooks
    # ==================================================================
    @mcp.tool(annotations=READ_ONLY)
    async def list_webhooks(ctx: Context) -> dict[str, Any]:
        """List this API key owner's registered webhooks without secrets (GET /webhooks, 'read' scope)."""
        return await _handlers(ctx).list_webhooks()

    @mcp.tool(annotations=WRITE_NON_DESTRUCTIVE)
    async def create_webhook(
        url: str,
        events: list[EventName],
        ctx: Context,
        secret: str | None = None,
    ) -> dict[str, Any]:
        """Register a webhook receiver for exact v1 event names (POST /webhooks, 'submit' scope).

        Deliveries include X-Watchtower-Event and X-Watchtower-Signature (HMAC-SHA256 hex).
        Response includes secret_once — store it immediately.
        """
        return await _handlers(ctx).create_webhook(
            url=url,
            events=list(events),
            secret=secret,
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_webhook(hook_id: str, ctx: Context) -> dict[str, Any]:
        """Delete one of this API key owner's webhook registrations by hook_id (DELETE /webhooks/{hook_id}, 'submit' scope)."""
        return await _handlers(ctx).delete_webhook(hook_id)

    # ==================================================================
    # MCP Resources
    # ==================================================================
    @mcp.resource("watchtower://printers", mime_type="application/json")
    async def resource_printers() -> str:
        """Live status snapshot of all visible Watchtower 3D printers."""
        return json.dumps(await _shared_handlers().list_printers(), indent=2)

    @mcp.resource("watchtower://printers/{printer_name}", mime_type="application/json")
    async def resource_printer(printer_name: str, ctx: Context) -> str:
        """Live status snapshot of a single Watchtower 3D printer."""
        return json.dumps(await _handlers(ctx).get_printer(printer_name), indent=2)

    @mcp.resource("watchtower://files", mime_type="application/json")
    async def resource_files() -> str:
        """Printable files currently available in the Watchtower library."""
        return json.dumps(await _shared_handlers().list_files(), indent=2)

    @mcp.resource("watchtower://spools", mime_type="application/json")
    async def resource_spools() -> str:
        """Full filament spool inventory and weight totals."""
        return json.dumps(await _shared_handlers().list_spools(), indent=2)

    @mcp.resource("watchtower://openapi", mime_type="application/json")
    async def resource_openapi() -> str:
        """Watchtower Public API OpenAPI 3.1 specification."""
        return json.dumps(await _shared_handlers().get_openapi_spec(), indent=2)

    # ==================================================================
    # MCP Prompts
    # ==================================================================
    @mcp.prompt()
    def farm_status_report() -> str:
        """Generate a concise operational status report for the entire 3D printer farm."""
        return (
            "Call `list_printers` to inspect every visible printer in Watchtower 3D. "
            "Summarize:\n"
            "1. Active prints (printer, file, progress %, current/total layers, ETA, nozzle/bed temps).\n"
            "2. Ready / Idle printers available for new jobs.\n"
            "3. Offline, Error, or Recovering printers requiring attention.\n"
            "4. Any abnormal/unreliable hotends reported on multi-hotend Bambu printers."
        )

    @mcp.prompt()
    def filament_inventory_audit(low_stock_grams: int = 200) -> str:
        """Audit filament spool inventory for low stock, empty spools, and missing metadata."""
        return (
            f"Call `list_spools` to review the Watchtower filament inventory. Identify:\n"
            f"1. Spools with remaining_weight <= {low_stock_grams}g (excluding sealed stock).\n"
            f"2. Empty or scrapped spools.\n"
            f"3. Spools missing location or tare_weight (needed for scale gross_weight updates).\n"
            f"4. Total remaining weight grouped by material_type."
        )

    @mcp.prompt()
    def safe_printer_recovery(printer_name: str) -> str:
        """Guided safety checklist before issuing Tier-C or emergency commands on a printer."""
        return (
            f"Inspect `{printer_name}` by calling `get_printer(printer_name={printer_name!r})`. "
            "If there is a live job (`job.id`), inspect it with `get_job`. "
            "Recommend the least-destructive recovery action first (e.g., `pause_job` or `cancel_job` "
            "before printer-level `cancel`, `power_off`, or `emergency_stop`), and explicitly ask the user "
            "to confirm before calling any Tier-C verb (`confirm=True`) or admin escalation (`force=True`)."
        )

    return mcp


def main() -> None:
    """CLI entrypoint for watchtower3d-mcp."""
    parser = argparse.ArgumentParser(
        prog="watchtower3d-mcp",
        description="MCP server for Watchtower 3D (Public API v1.8.0).",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        help="MCP transport to run (default: stdio, or MCP_TRANSPORT env var).",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="Bind host for HTTP/SSE transports (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8000")),
        help="Bind port for HTTP/SSE transports (default: 8000).",
    )
    args = parser.parse_args()

    if args.transport == "stdio":
        create_server().run("stdio")
        return

    try:
        auth = load_auth_settings()
    except AuthConfigError as exc:
        print(f"watchtower3d-mcp: {exc}", file=sys.stderr)
        sys.exit(2)
    run_http(create_server(), args.transport, args.host, args.port, auth)


def run_http(server: MCPServer, transport: str, host: str, port: int, auth: AuthSettings) -> None:
    """Serve an HTTP transport, wrapped in bearer-token auth unless explicitly disabled."""
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(message)s")
    logger.setLevel(logging.INFO)

    if transport == "sse":
        app = server.sse_app(host=host)
    else:
        app = server.streamable_http_app(host=host)

    if auth.enabled:
        oauth = OAuthValidator(auth.oauth) if auth.oauth else None
        app = BearerAuthMiddleware(app, auth.tokens, oauth)
        if auth.tokens:
            logger.info("Static bearer token authentication enabled (%d token(s)).", len(auth.tokens))
        if auth.oauth:
            logger.info(
                "OAuth enabled: issuer=%s audience=%s resource=%s required_scopes=%s",
                auth.oauth.issuer, ",".join(auth.oauth.audiences), auth.oauth.resource_url,
                " ".join(auth.oauth.required_scopes) or "(none)",
            )
    else:
        logger.warning(
            "MCP_AUTH_DISABLED=true: the MCP endpoint is UNAUTHENTICATED. Anyone who can reach it "
            "can act with your Watchtower API key. Only use this behind an authenticating proxy."
        )
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
