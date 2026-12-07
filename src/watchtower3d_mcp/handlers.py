"""Framework-agnostic async handlers for all 23 Watchtower Public API v1.8.0 endpoints."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from .client import WatchtowerClient, encode_path_segment
from .models import (
    ALLOWED_FILE_EXTENSIONS,
    OrderItemInput,
    ShippingAddressInput,
    WatchtowerValidationError,
    validate_order_create,
    validate_printer_command,
    validate_spool_create,
    validate_spool_filters,
    validate_spool_patch,
    validate_spool_usage,
    validate_submit_job,
    validate_webhook_create,
)


class WatchtowerHandlers:
    """Implements all 23 Watchtower Public API v1.8.0 operations."""

    def __init__(self, client: WatchtowerClient) -> None:
        self.client = client

    # ------------------------------------------------------------------
    # System / Connectivity
    # ------------------------------------------------------------------
    async def ping(self) -> dict[str, Any]:
        return await self.client.request("GET", "/ping")

    async def get_openapi_spec(self) -> dict[str, Any]:
        return await self.client.request("GET", "/openapi.json", require_auth=False)

    # ------------------------------------------------------------------
    # Printers & Control
    # ------------------------------------------------------------------
    async def list_printers(self) -> dict[str, Any]:
        return await self.client.request("GET", "/printers")

    async def get_printer(self, printer_name: str) -> dict[str, Any]:
        if not printer_name or not printer_name.strip():
            raise WatchtowerValidationError("'printer_name' must be non-empty.")
        return await self.client.request(
            "GET", f"/printers/{encode_path_segment(printer_name)}"
        )

    async def printer_command(
        self,
        printer_name: str,
        command: str,
        *,
        args: dict[str, Any] | None = None,
        confirm: bool | None = None,
        force: bool | None = None,
    ) -> dict[str, Any]:
        if not printer_name or not printer_name.strip():
            raise WatchtowerValidationError("'printer_name' must be non-empty.")
        body = validate_printer_command(command, args=args, confirm=confirm, force=force)
        return await self.client.request(
            "POST",
            f"/printers/{encode_path_segment(printer_name)}/commands",
            json_body=body,
        )

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------
    async def list_files(self) -> dict[str, Any]:
        return await self.client.request("GET", "/files")

    async def upload_file(
        self,
        *,
        file_path: str | None = None,
        filename: str | None = None,
        content_base64: str | None = None,
    ) -> dict[str, Any]:
        has_path = bool(file_path and file_path.strip())
        has_b64 = bool(content_base64 and content_base64.strip())
        if has_path == has_b64:
            raise WatchtowerValidationError(
                "Provide either 'file_path' (local file on disk) OR 'content_base64' + 'filename'."
            )

        if has_path:
            path = Path(file_path)  # type: ignore[arg-type]
            if not path.is_file():
                raise WatchtowerValidationError(f"File not found: {file_path}")
            upload_name = filename or path.name
            raw_bytes = path.read_bytes()
        else:
            if not filename or not filename.strip():
                raise WatchtowerValidationError(
                    "'filename' is required when uploading via 'content_base64'."
                )
            upload_name = filename.strip()
            try:
                raw_bytes = base64.b64decode(content_base64, validate=True)  # type: ignore[arg-type]
            except Exception as exc:
                raise WatchtowerValidationError(f"Invalid base64 content: {exc}") from exc

        suffix = Path(upload_name).suffix.lower()
        if suffix not in ALLOWED_FILE_EXTENSIONS:
            raise WatchtowerValidationError(
                f"Unsupported file extension {suffix!r}. Watchtower accepts only: "
                f"{', '.join(sorted(ALLOWED_FILE_EXTENSIONS))}."
            )

        files = {"file": (upload_name, raw_bytes, "application/octet-stream")}
        return await self.client.request("POST", "/files", files=files)

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    async def submit_job(
        self,
        *,
        file_ref: str | None = None,
        sku: str | None = None,
        job_name: str | None = None,
        preferred_printer: str | None = None,
        priority: int | None = None,
        quantity: int = 1,
    ) -> dict[str, Any]:
        body = validate_submit_job(
            file_ref=file_ref,
            sku=sku,
            job_name=job_name,
            preferred_printer=preferred_printer,
            priority=priority,
            quantity=quantity,
        )
        return await self.client.request("POST", "/jobs", json_body=body)

    async def get_job(self, job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise WatchtowerValidationError("'job_id' must be >= 1.")
        return await self.client.request("GET", f"/jobs/{job_id}")

    async def cancel_job(self, job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise WatchtowerValidationError("'job_id' must be >= 1.")
        return await self.client.request("POST", f"/jobs/{job_id}/cancel")

    async def pause_job(self, job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise WatchtowerValidationError("'job_id' must be >= 1.")
        return await self.client.request("POST", f"/jobs/{job_id}/pause")

    async def resume_job(self, job_id: int) -> dict[str, Any]:
        if job_id < 1:
            raise WatchtowerValidationError("'job_id' must be >= 1.")
        return await self.client.request("POST", f"/jobs/{job_id}/resume")

    # ------------------------------------------------------------------
    # Filament Spools
    # ------------------------------------------------------------------
    async def list_spools(
        self,
        *,
        status: str | None = None,
        material_type: str | None = None,
        qr_token: str | None = None,
        integration_tag_uid: str | None = None,
        scanned_uid: str | None = None,
    ) -> dict[str, Any]:
        params = validate_spool_filters(
            status=status,
            material_type=material_type,
            qr_token=qr_token,
            integration_tag_uid=integration_tag_uid,
            scanned_uid=scanned_uid,
        )
        return await self.client.request("GET", "/spools", params=params or None)

    async def get_spool(self, spool_id: int) -> dict[str, Any]:
        if spool_id < 1:
            raise WatchtowerValidationError("'spool_id' must be >= 1.")
        return await self.client.request("GET", f"/spools/{spool_id}")

    async def add_spool(
        self,
        *,
        material_type: str,
        color: str,
        variant: str | None = None,
        color_hex: str | None = None,
        manufacturer: str | None = None,
        sku: str | None = None,
        initial_weight: float | None = None,
        remaining_weight: float | None = None,
        tare_weight: float | None = None,
        diameter: float | None = None,
        density: float | None = None,
        cost: float | None = None,
        location: str | None = None,
        status: str | None = None,
        quantity: int | None = None,
        individual: bool | None = None,
        integration_tag_uid: str | None = None,
        purchase_date: str | None = None,
        expiry_date: str | None = None,
        last_dried: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "material_type": material_type,
            "color": color,
            "variant": variant,
            "color_hex": color_hex,
            "manufacturer": manufacturer,
            "sku": sku,
            "initial_weight": initial_weight,
            "remaining_weight": remaining_weight,
            "tare_weight": tare_weight,
            "diameter": diameter,
            "density": density,
            "cost": cost,
            "location": location,
            "status": status,
            "quantity": quantity,
            "individual": individual,
            "integration_tag_uid": integration_tag_uid,
            "purchase_date": purchase_date,
            "expiry_date": expiry_date,
            "last_dried": last_dried,
            "notes": notes,
        }
        payload = {k: v for k, v in raw.items() if v is not None}
        validate_spool_create(payload)
        return await self.client.request("POST", "/spools", json_body=payload)

    async def update_spool(
        self,
        spool_id: int,
        *,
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
        diameter: float | None = None,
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
        if spool_id < 1:
            raise WatchtowerValidationError("'spool_id' must be >= 1.")
        if clear_tare_weight and tare_weight is not None:
            raise WatchtowerValidationError(
                "Cannot specify both 'tare_weight' and 'clear_tare_weight=True'."
            )
        if clear_integration_tag_uid and integration_tag_uid is not None:
            raise WatchtowerValidationError(
                "Cannot specify both 'integration_tag_uid' and 'clear_integration_tag_uid=True'."
            )

        raw: dict[str, Any] = {
            "material_type": material_type,
            "color": color,
            "variant": variant,
            "color_hex": color_hex,
            "manufacturer": manufacturer,
            "sku": sku,
            "initial_weight": initial_weight,
            "remaining_weight": remaining_weight,
            "gross_weight": gross_weight,
            "tare_weight": tare_weight,
            "diameter": diameter,
            "density": density,
            "cost": cost,
            "location": location,
            "integration_tag_uid": integration_tag_uid,
            "purchase_date": purchase_date,
            "expiry_date": expiry_date,
            "last_dried": last_dried,
            "notes": notes,
        }
        payload: dict[str, Any] = {k: v for k, v in raw.items() if v is not None}
        if clear_tare_weight:
            payload["tare_weight"] = None
        if clear_integration_tag_uid:
            payload["integration_tag_uid"] = None

        validate_spool_patch(payload)
        return await self.client.request("PATCH", f"/spools/{spool_id}", json_body=payload)

    async def record_spool_usage(
        self,
        spool_id: int,
        amount_grams: float,
        *,
        job_id: int | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        if spool_id < 1:
            raise WatchtowerValidationError("'spool_id' must be >= 1.")
        body = validate_spool_usage(amount_grams=amount_grams, job_id=job_id, notes=notes)
        return await self.client.request("POST", f"/spools/{spool_id}/usage", json_body=body)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    async def create_order(
        self,
        *,
        external_order_id: str,
        customer_name: str,
        items: list[OrderItemInput],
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
        raw: dict[str, Any] = {
            "external_order_id": external_order_id,
            "customer_name": customer_name,
            "items": items,
            "external_order_number": external_order_number,
            "currency": currency,
            "total_amount": total_amount,
            "customer_email": customer_email,
            "customer_note": customer_note,
            "shipping_address": shipping_address,
            "shipping_method": shipping_method,
            "tags": tags,
            "placed_at": placed_at,
        }
        payload = {k: v for k, v in raw.items() if v is not None}
        validate_order_create(payload)
        return await self.client.request("POST", "/orders", json_body=payload)

    async def get_order(self, order_id: str) -> dict[str, Any]:
        if not order_id or not order_id.strip():
            raise WatchtowerValidationError("'order_id' must be a non-empty UUID string.")
        return await self.client.request("GET", f"/orders/{encode_path_segment(order_id)}")

    async def get_order_fulfillment(self, order_id: str) -> dict[str, Any]:
        if not order_id or not order_id.strip():
            raise WatchtowerValidationError("'order_id' must be a non-empty UUID string.")
        return await self.client.request(
            "GET", f"/orders/{encode_path_segment(order_id)}/fulfillment"
        )

    # ------------------------------------------------------------------
    # Webhooks
    # ------------------------------------------------------------------
    async def list_webhooks(self) -> dict[str, Any]:
        return await self.client.request("GET", "/webhooks")

    async def create_webhook(
        self,
        *,
        url: str,
        events: list[str],
        secret: str | None = None,
    ) -> dict[str, Any]:
        body = validate_webhook_create(url=url, events=events, secret=secret)
        return await self.client.request("POST", "/webhooks", json_body=body)

    async def delete_webhook(self, hook_id: str) -> dict[str, Any]:
        if not hook_id or not hook_id.strip():
            raise WatchtowerValidationError("'hook_id' must be non-empty.")
        return await self.client.request("DELETE", f"/webhooks/{encode_path_segment(hook_id)}")
