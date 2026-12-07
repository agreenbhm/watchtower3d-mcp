"""Schemas, enums, and client-side validators for Watchtower Public API v1.8.0."""

from __future__ import annotations

import re
from typing import Any, Literal, TypedDict

# Frozen v1.8.0 event catalog (exact match, no wildcards)
EventName = Literal[
    "queue.job_submitted",
    "queue.job_assigned",
    "queue.job_printing",
    "queue.job_completed",
    "queue.job_failed",
    "queue.job_cancelled",
    "printer.online",
    "printer.offline",
    "alarm.raised",
    "alarm.cleared",
    "vision.failure_detected",
    "shop.order.fulfilled",
    "shop.order.ready_to_ship",
    "shop.order.status_changed",
]

EVENT_NAMES: tuple[str, ...] = (
    "queue.job_submitted",
    "queue.job_assigned",
    "queue.job_printing",
    "queue.job_completed",
    "queue.job_failed",
    "queue.job_cancelled",
    "printer.online",
    "printer.offline",
    "alarm.raised",
    "alarm.cleared",
    "vision.failure_detected",
    "shop.order.fulfilled",
    "shop.order.ready_to_ship",
    "shop.order.status_changed",
)

# Unified printer control verb catalog
PrinterCommand = Literal[
    "lights_on",
    "lights_off",
    "set_ready",
    "clear_ready",
    "pause",
    "resume",
    "cancel",
    "set_temp",
    "jog",
    "home",
    "power_on",
    "power_off",
    "emergency_stop",
]

PRINTER_COMMANDS: tuple[str, ...] = (
    "lights_on",
    "lights_off",
    "set_ready",
    "clear_ready",
    "pause",
    "resume",
    "cancel",
    "set_temp",
    "jog",
    "home",
    "power_on",
    "power_off",
    "emergency_stop",
)

TIER_C_COMMANDS: frozenset[str] = frozenset(
    {"cancel", "set_temp", "jog", "home", "power_on", "power_off", "emergency_stop"}
)
FORCE_ALLOWED_COMMANDS: frozenset[str] = frozenset({"power_off", "emergency_stop"})

ALLOWED_FILE_EXTENSIONS: frozenset[str] = frozenset({".gcode", ".3mf", ".bgcode"})

TEMP_BOUNDS: dict[str, tuple[float, float]] = {
    "nozzle": (0.0, 300.0),
    "bed": (0.0, 120.0),
    "chamber": (0.0, 60.0),
}

SPOOL_CREATE_STATUSES: frozenset[str] = frozenset({"available", "sealed"})
SPOOL_DIAMETERS: frozenset[float] = frozenset({1.75, 2.85})

EXTERNAL_ORDER_ID_RE = re.compile(r"^[A-Za-z0-9._:/#-]+$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

ORDER_ITEM_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"product_name", "sku", "variant_name", "personalization", "quantity", "unit_price"}
)
SHIPPING_ADDRESS_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "first_name",
        "last_name",
        "address1",
        "address2",
        "city",
        "state",
        "province",
        "province_code",
        "zip",
        "postal_code",
        "country",
        "country_code",
        "phone",
    }
)


class ShippingAddressInput(TypedDict, total=False):
    """Write-only shipping address accepted by POST /orders (max 200 chars per field)."""

    name: str | None
    first_name: str | None
    last_name: str | None
    address1: str | None
    address2: str | None
    city: str | None
    state: str | None
    province: str | None
    province_code: str | None
    zip: str | None
    postal_code: str | None
    country: str | None
    country_code: str | None
    phone: str | None


class OrderItemInput(TypedDict, total=False):
    """One line item in POST /orders (requires product_name or sku)."""

    product_name: str | None
    sku: str | None
    variant_name: str | None
    personalization: str | None
    quantity: int
    unit_price: float | None


class WatchtowerValidationError(ValueError):
    """Raised when tool arguments violate Watchtower API v1.8.0 constraints."""


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def validate_printer_command(
    command: str,
    args: dict[str, Any] | None = None,
    confirm: bool | None = None,
    force: bool | None = None,
) -> dict[str, Any]:
    """Validate and build the JSON body for POST /printers/{printer_name}/commands."""
    if command not in PRINTER_COMMANDS:
        raise WatchtowerValidationError(
            f"Unknown command {command!r}. Must be one of: {', '.join(PRINTER_COMMANDS)}."
        )

    if command in TIER_C_COMMANDS and confirm is not True:
        raise WatchtowerValidationError(
            f"Command {command!r} is a Tier-C verb and requires confirm=True."
        )

    if command == "emergency_stop" and force is not True:
        raise WatchtowerValidationError(
            "Command 'emergency_stop' is admin-only and requires both confirm=True and force=True."
        )

    if force is not None and command not in FORCE_ALLOWED_COMMANDS:
        raise WatchtowerValidationError(
            f"'force' is only applicable to {sorted(FORCE_ALLOWED_COMMANDS)}, not {command!r}."
        )

    if command == "set_temp":
        if not isinstance(args, dict):
            raise WatchtowerValidationError(
                "set_temp requires args={'target': 'nozzle'|'bed'|'chamber', 'temp': number, 'tool'?: 0..3}."
            )
        target = args.get("target")
        if target not in TEMP_BOUNDS:
            raise WatchtowerValidationError(
                f"set_temp target must be one of {list(TEMP_BOUNDS)}, got {target!r}."
            )
        temp = args.get("temp")
        if not isinstance(temp, (int, float)) or isinstance(temp, bool):
            raise WatchtowerValidationError("set_temp 'temp' must be a number.")
        low, high = TEMP_BOUNDS[target]
        if not (low <= temp <= high):
            raise WatchtowerValidationError(
                f"set_temp {target} temp must be between {low} and {high} C, got {temp}."
            )
        if "tool" in args and args["tool"] is not None:
            tool = args["tool"]
            if not isinstance(tool, int) or isinstance(tool, bool) or not (0 <= tool <= 3):
                raise WatchtowerValidationError("set_temp 'tool' must be an integer 0..3.")

    elif command == "jog":
        if not isinstance(args, dict):
            raise WatchtowerValidationError(
                "jog requires args={'axis': 'x'|'y'|'z', 'distance': number}."
            )
        axis = args.get("axis")
        if axis not in ("x", "y", "z"):
            raise WatchtowerValidationError(
                f"jog 'axis' must be 'x', 'y', or 'z', got {axis!r}."
            )
        dist = args.get("distance")
        if not isinstance(dist, (int, float)) or isinstance(dist, bool):
            raise WatchtowerValidationError("jog 'distance' must be a number.")
        if dist == 0 or abs(dist) > 100:
            raise WatchtowerValidationError(
                f"jog 'distance' must satisfy 0 < |distance| <= 100 mm, got {dist}."
            )

    elif command == "home" and args is not None:
        if not isinstance(args, dict):
            raise WatchtowerValidationError("home 'args' must be an object like {'axes': 'all'}.")
        axes = args.get("axes")
        if axes is not None and axes not in ("all", "x", "y", "z"):
            raise WatchtowerValidationError(
                f"home 'axes' must be 'all', 'x', 'y', or 'z', got {axes!r}."
            )

    body: dict[str, Any] = {"command": command}
    if args is not None:
        body["args"] = args
    if confirm is not None:
        body["confirm"] = confirm
    if force is not None:
        body["force"] = force
    return body


def validate_submit_job(
    *,
    file_ref: str | None = None,
    sku: str | None = None,
    job_name: str | None = None,
    preferred_printer: str | None = None,
    priority: int | None = None,
    quantity: int = 1,
) -> dict[str, Any]:
    """Validate and build the JSON body for POST /jobs."""
    has_file = bool(file_ref and file_ref.strip())
    has_sku = bool(sku and sku.strip())
    if has_file == has_sku:
        raise WatchtowerValidationError(
            "Provide exactly one of 'file_ref' (library UUID) or 'sku', never both or neither."
        )
    if not (1 <= quantity <= 100):
        raise WatchtowerValidationError(f"'quantity' must be between 1 and 100, got {quantity}.")
    if priority is not None and not (1 <= priority <= 100):
        raise WatchtowerValidationError(f"'priority' must be between 1 and 100, got {priority}.")

    body: dict[str, Any] = {"quantity": quantity}
    if has_file:
        body["file_ref"] = file_ref.strip()  # type: ignore[union-attr]
    else:
        body["sku"] = sku.strip()  # type: ignore[union-attr]
    if job_name is not None:
        body["job_name"] = job_name
    if preferred_printer is not None:
        body["preferred_printer"] = preferred_printer
    if priority is not None:
        body["priority"] = priority
    return body


def validate_spool_filters(
    *,
    status: str | None = None,
    material_type: str | None = None,
    qr_token: str | None = None,
    integration_tag_uid: str | None = None,
    scanned_uid: str | None = None,
) -> dict[str, str]:
    """Validate and build query parameters for GET /spools."""
    params: dict[str, str] = {}
    if status is not None:
        params["status"] = status
    if material_type is not None:
        params["material_type"] = material_type
    if qr_token is not None:
        if not qr_token.strip() or len(qr_token) > 128:
            raise WatchtowerValidationError("'qr_token' must be 1..128 non-empty characters.")
        params["qr_token"] = qr_token
    if integration_tag_uid is not None:
        if not integration_tag_uid.strip() or len(integration_tag_uid) > 64:
            raise WatchtowerValidationError(
                "'integration_tag_uid' must be 1..64 non-empty characters."
            )
        params["integration_tag_uid"] = integration_tag_uid
    if scanned_uid is not None:
        if not scanned_uid.strip() or len(scanned_uid) > 64:
            raise WatchtowerValidationError("'scanned_uid' must be 1..64 non-empty characters.")
        params["scanned_uid"] = scanned_uid
    return params


def validate_spool_create(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the JSON body for POST /spools."""
    material_type = payload.get("material_type")
    color = payload.get("color")
    if not isinstance(material_type, str) or not material_type.strip():
        raise WatchtowerValidationError("'material_type' is required and must be non-empty.")
    if not isinstance(color, str) or not color.strip():
        raise WatchtowerValidationError("'color' is required and must be non-empty.")

    status = payload.get("status", "available")
    if status not in SPOOL_CREATE_STATUSES:
        raise WatchtowerValidationError(
            f"'status' must be one of {sorted(SPOOL_CREATE_STATUSES)}, got {status!r}."
        )

    diameter = payload.get("diameter", 1.75)
    if diameter not in SPOOL_DIAMETERS:
        raise WatchtowerValidationError(
            f"'diameter' must be 1.75 or 2.85 mm, got {diameter!r}."
        )

    quantity = payload.get("quantity", 1)
    if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
        raise WatchtowerValidationError("'quantity' must be an integer >= 1.")

    individual = payload.get("individual", False)
    if "initial_weight" in payload and payload["initial_weight"] is not None:
        if not (0 < payload["initial_weight"] <= 100000):
            raise WatchtowerValidationError("'initial_weight' must be > 0 and <= 100000 grams.")
    if "remaining_weight" in payload and payload["remaining_weight"] is not None:
        if not (0 <= payload["remaining_weight"] <= 100000):
            raise WatchtowerValidationError("'remaining_weight' must be 0..100000 grams.")
    if "tare_weight" in payload and payload["tare_weight"] is not None:
        if not (0 < payload["tare_weight"] <= 100000):
            raise WatchtowerValidationError("'tare_weight' must be > 0 and <= 100000 grams.")
    if "density" in payload and payload["density"] is not None:
        if not (0.5 <= payload["density"] <= 5.0):
            raise WatchtowerValidationError("'density' must be 0.5..5.0 g/cm^3.")
    if "cost" in payload and payload["cost"] is not None:
        if not (0 <= payload["cost"] <= 100000):
            raise WatchtowerValidationError("'cost' must be 0..100000.")

    tag = payload.get("integration_tag_uid")
    if tag is not None:
        if not (1 <= len(tag) <= 64) or _has_control_chars(tag):
            raise WatchtowerValidationError(
                "'integration_tag_uid' must be 1..64 characters with no control characters."
            )
        creates_multiple_ids = quantity > 1 and (status == "available" or bool(individual))
        if creates_multiple_ids:
            raise WatchtowerValidationError(
                "'integration_tag_uid' cannot be set when adding multiple individual spool IDs."
            )

    return payload


def validate_spool_patch(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the JSON body for PATCH /spools/{spool_id}."""
    if not payload:
        raise WatchtowerValidationError(
            "PATCH /spools/{spool_id} requires at least one field to update."
        )
    if "status" in payload or "quantity" in payload:
        raise WatchtowerValidationError(
            "'status' and 'quantity' cannot be changed via PATCH /spools/{spool_id}."
        )
    if "gross_weight" in payload and "remaining_weight" in payload:
        raise WatchtowerValidationError(
            "Cannot send both 'gross_weight' and 'remaining_weight' in the same update."
        )
    if "gross_weight" in payload:
        gw = payload["gross_weight"]
        if not (0 <= gw <= 100000):
            raise WatchtowerValidationError("'gross_weight' must be 0..100000 grams.")
        if "tare_weight" in payload and payload["tare_weight"] is None:
            raise WatchtowerValidationError(
                "Cannot send 'gross_weight' while clearing 'tare_weight'."
            )
        if "tare_weight" in payload and gw < payload["tare_weight"]:
            raise WatchtowerValidationError(
                "'gross_weight' cannot be less than 'tare_weight'."
            )
    if "remaining_weight" in payload and payload["remaining_weight"] is not None:
        if not (0 <= payload["remaining_weight"] <= 100000):
            raise WatchtowerValidationError("'remaining_weight' must be 0..100000 grams.")
    if "initial_weight" in payload and payload["initial_weight"] is not None:
        if not (0 < payload["initial_weight"] <= 100000):
            raise WatchtowerValidationError("'initial_weight' must be > 0 and <= 100000 grams.")
    if "tare_weight" in payload and payload["tare_weight"] is not None:
        if not (0 < payload["tare_weight"] <= 100000):
            raise WatchtowerValidationError("'tare_weight' must be > 0 and <= 100000 grams.")
    if "diameter" in payload and payload["diameter"] not in SPOOL_DIAMETERS:
        raise WatchtowerValidationError("'diameter' must be 1.75 or 2.85 mm.")
    if "density" in payload and payload["density"] is not None:
        if not (0.5 <= payload["density"] <= 5.0):
            raise WatchtowerValidationError("'density' must be 0.5..5.0 g/cm^3.")
    if "cost" in payload and payload["cost"] is not None:
        if not (0 <= payload["cost"] <= 100000):
            raise WatchtowerValidationError("'cost' must be 0..100000.")
    if "integration_tag_uid" in payload and payload["integration_tag_uid"] is not None:
        tag = payload["integration_tag_uid"]
        if not (1 <= len(tag) <= 64) or _has_control_chars(tag):
            raise WatchtowerValidationError(
                "'integration_tag_uid' must be 1..64 characters with no control characters."
            )
    return payload


def validate_spool_usage(
    amount_grams: float, job_id: int | None = None, notes: str | None = None
) -> dict[str, Any]:
    """Validate and build the JSON body for POST /spools/{spool_id}/usage."""
    if not (0 < amount_grams <= 100000):
        raise WatchtowerValidationError("'amount_grams' must be > 0 and <= 100000.")
    if job_id is not None and job_id < 1:
        raise WatchtowerValidationError("'job_id' must be >= 1.")
    body: dict[str, Any] = {"amount_grams": amount_grams}
    if job_id is not None:
        body["job_id"] = job_id
    if notes is not None:
        body["notes"] = notes
    return body


def validate_order_create(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate the JSON body for POST /orders."""
    ext_id = payload.get("external_order_id", "")
    if not isinstance(ext_id, str) or not (1 <= len(ext_id) <= 128) or not EXTERNAL_ORDER_ID_RE.match(ext_id):
        raise WatchtowerValidationError(
            "'external_order_id' must be 1..128 chars matching ^[A-Za-z0-9._:/#-]+$."
        )

    customer_name = payload.get("customer_name", "")
    if not isinstance(customer_name, str) or not (1 <= len(customer_name) <= 120):
        raise WatchtowerValidationError("'customer_name' must be 1..120 characters.")

    currency = payload.get("currency")
    if currency is not None and not CURRENCY_RE.match(currency):
        raise WatchtowerValidationError("'currency' must be a 3-letter uppercase code (e.g. USD).")

    total_amount = payload.get("total_amount")
    if total_amount is not None and total_amount < 0:
        raise WatchtowerValidationError("'total_amount' must be >= 0.")

    items = payload.get("items")
    if not isinstance(items, list) or not (1 <= len(items) <= 100):
        raise WatchtowerValidationError("'items' must contain between 1 and 100 order lines.")

    total_units = 0
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise WatchtowerValidationError(f"items[{idx}] must be an object.")
        unknown = set(item.keys()) - ORDER_ITEM_ALLOWED_KEYS
        if unknown:
            raise WatchtowerValidationError(
                f"items[{idx}] contains unsupported keys: {sorted(unknown)}."
            )
        if not item.get("product_name") and not item.get("sku"):
            raise WatchtowerValidationError(
                f"items[{idx}] requires at least 'product_name' or 'sku'."
            )
        qty = item.get("quantity", 1)
        if not isinstance(qty, int) or isinstance(qty, bool) or not (1 <= qty <= 1000):
            raise WatchtowerValidationError(f"items[{idx}].quantity must be an integer 1..1000.")
        total_units += qty
        unit_price = item.get("unit_price")
        if unit_price is not None and unit_price < 0:
            raise WatchtowerValidationError(f"items[{idx}].unit_price must be >= 0.")

    if total_units > 500:
        raise WatchtowerValidationError(
            f"Total units across all order lines cannot exceed 500 (got {total_units})."
        )

    shipping = payload.get("shipping_address")
    if shipping is not None:
        if not isinstance(shipping, dict):
            raise WatchtowerValidationError("'shipping_address' must be an object.")
        unknown_addr = set(shipping.keys()) - SHIPPING_ADDRESS_ALLOWED_KEYS
        if unknown_addr:
            raise WatchtowerValidationError(
                f"'shipping_address' contains unsupported keys: {sorted(unknown_addr)}."
            )
        for key, val in shipping.items():
            if val is not None and (not isinstance(val, str) or len(val) > 200):
                raise WatchtowerValidationError(
                    f"shipping_address.{key} must be a string of at most 200 characters."
                )

    return payload


def validate_webhook_create(
    url: str, events: list[str], secret: str | None = None
) -> dict[str, Any]:
    """Validate and build the JSON body for POST /webhooks."""
    if not (url.startswith("http://") or url.startswith("https://")):
        raise WatchtowerValidationError("'url' must start with http:// or https://.")
    if not events:
        raise WatchtowerValidationError("'events' must contain at least one event name.")
    invalid_events = [ev for ev in events if ev not in EVENT_NAMES]
    if invalid_events:
        raise WatchtowerValidationError(
            f"Unknown event names (no wildcards allowed): {invalid_events}. "
            f"Valid events: {', '.join(EVENT_NAMES)}."
        )
    body: dict[str, Any] = {"url": url, "events": list(events)}
    if secret is not None:
        if not (16 <= len(secret) <= 128):
            raise WatchtowerValidationError("'secret' must be 16..128 characters if provided.")
        body["secret"] = secret
    return body
