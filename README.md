# Watchtower 3D MCP Server

Model Context Protocol (MCP) server for the **Watchtower 3D Public API v1.8.0**, exposing all 23 REST endpoints as typed MCP tools, plus live resources and operational prompts.

## Features

- **Full Public API v1.8.0 coverage (23 tools)**:
  - **System**: `ping`, `get_openapi_spec`
  - **Printers & Control**: `list_printers`, `get_printer`, `printer_command` (all 13 unified verbs, Tier-C `confirm=True` guard, admin `force=True` escalation, `set_temp`/`jog`/`home` validation)
  - **Library Files**: `list_files`, `upload_file` (`.gcode`, `.3mf`, `.bgcode` via local `file_path` or `content_base64`)
  - **Jobs**: `submit_job` (by `file_ref` UUID or `sku`), `get_job`, `cancel_job`, `pause_job`, `resume_job`
  - **Filament Spools**: `list_spools` (all 5 filters including `scanned_uid`), `get_spool`, `add_spool`, `update_spool` (supports scale `gross_weight` and explicit clearing of `tare_weight` / `integration_tag_uid`), `record_spool_usage`
  - **Orders**: `create_order` (idempotent via `external_order_id`), `get_order`, `get_order_fulfillment`
  - **Webhooks**: `list_webhooks`, `create_webhook` (all 14 frozen v1 event names), `delete_webhook`
- **5 MCP Resources**: `watchtower://printers`, `watchtower://printers/{printer_name}`, `watchtower://files`, `watchtower://spools`, `watchtower://openapi`
- **3 MCP Prompts**: `farm_status_report`, `filament_inventory_audit`, `safe_printer_recovery`
- **API-aware error & rate-limit handling**: Surfaces Watchtower `error_code` values (`STALE_JOB`, `CONFIRM_REQUIRED`, `FORCE_REQUIRED`, `IDENTITY_LOCKED`, `DUPLICATE_ORDER`, `INSUFFICIENT_FILAMENT`, etc.) alongside `RateLimit-Limit`, `RateLimit-Remaining`, and `Retry-After` headers.

## Installation

Requires Python 3.10+.

```bash
cd watchtower3d-mcp
pip install -e .
```

Or with `uv`:

```bash
cd watchtower3d-mcp
uv sync
```

## Configuration

Copy `.env.example` or export environment variables in your MCP client config:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `WATCHTOWER_URL` | Yes | — | Base URL of your Watchtower instance (e.g. `http://192.168.1.50:8080`). `/api/public/v1` is appended automatically if omitted. |
| `WATCHTOWER_API_KEY` | Yes* | — | API key minted in Watchtower (**My Account → API Keys**, `wt_...`). (*Optional only for key-less `get_openapi_spec`.) |
| `WATCHTOWER_AUTH_MODE` | No | `bearer` | `bearer` (`Authorization: Bearer ...`) or `x-api-key` (`X-API-Key: ...`). |
| `WATCHTOWER_TIMEOUT` | No | `30` | HTTP timeout in seconds (`power_on`/`power_off` wait up to 15s for accessory plugs). |
| `WATCHTOWER_VERIFY_SSL` | No | `true` | Set to `false` for self-signed HTTPS certificates on a local LAN. |
| `MCP_TRANSPORT` | No | `stdio` | `stdio`, `streamable-http`, or `sse`. |

## Client Setup (Claude Desktop / Cursor / VS Code)

Add this entry to your MCP client configuration (e.g. `claude_desktop_config.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "watchtower3d": {
      "command": "watchtower3d-mcp",
      "env": {
        "WATCHTOWER_URL": "http://192.168.1.50:8080",
        "WATCHTOWER_API_KEY": "wt_your_32_hex_key"
      }
    }
  }
}
```

Or run over Streamable HTTP for remote/LAN MCP clients:

```bash
watchtower3d-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

## Running Tests

The test suite uses Python's built-in `unittest` and `httpx.MockTransport` (no live Watchtower instance required):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Docker

The image defaults to `streamable-http` on `0.0.0.0:8000` (endpoint: `/mcp`).

```bash
cp .env.example .env   # set WATCHTOWER_URL / WATCHTOWER_API_KEY; remove MCP_TRANSPORT=stdio
docker compose up -d --build
# or
docker build -t watchtower3d-mcp .
docker run -d -p 127.0.0.1:8000:8000 --env-file .env -e MCP_TRANSPORT=streamable-http watchtower3d-mcp
```

The HTTP endpoint has no authentication of its own — anyone who can reach it can use your Watchtower API key's scopes. Keep it bound to localhost or behind an authenticating reverse proxy.

stdio mode (MCP client launches the container):

```json
{
  "mcpServers": {
    "watchtower3d": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "--env-file", "/path/to/.env",
               "-e", "MCP_TRANSPORT=stdio", "watchtower3d-mcp"]
    }
  }
}
```

The source OpenAPI spec is in `docs/openapi.json`.
