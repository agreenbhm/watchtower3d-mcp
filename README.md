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

## Quick Start (Docker)

A prebuilt multi-arch image (`linux/amd64`, `linux/arm64`) is published to GitHub Container Registry:

```
ghcr.io/agreenbhm/watchtower3d-mcp:latest
```

It serves MCP over Streamable HTTP on port `8000` at `/mcp`, protected by a bearer token you choose. **The server will not start without one.** Generate it once and keep it; your MCP clients need the same value:

```bash
openssl rand -hex 32
```

### docker run

```bash
docker run -d --name watchtower3d-mcp --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  -e WATCHTOWER_URL=http://192.168.1.50:8080 \
  -e WATCHTOWER_API_KEY=wt_your_32_hex_key \
  -e MCP_AUTH_TOKEN=CHANGE_ME_generated_token \
  ghcr.io/agreenbhm/watchtower3d-mcp:latest
```

Or keep settings in a file (see [`.env.example`](.env.example)) and pass `--env-file .env` instead of the `-e` flags.

### docker compose

Create a `docker-compose.yml` (or use the one in this repo):

```yaml
services:
  watchtower3d-mcp:
    image: ghcr.io/agreenbhm/watchtower3d-mcp:latest
    container_name: watchtower3d-mcp
    restart: unless-stopped
    ports:
      - "127.0.0.1:8000:8000"
    environment:
      WATCHTOWER_URL: http://192.168.1.50:8080
      WATCHTOWER_API_KEY: wt_your_32_hex_key
      MCP_AUTH_TOKEN: CHANGE_ME_generated_token
      # WATCHTOWER_VERIFY_SSL: "true"   # enforce TLS verification (trusted cert only)
```

```bash
docker compose up -d
docker compose logs -f        # "Uvicorn running on http://0.0.0.0:8000"
docker compose pull && docker compose up -d   # update
```

### Notes

- `WATCHTOWER_URL` is resolved from inside the container: `localhost` there is the container itself. Use the host's LAN IP/hostname, or `http://host.docker.internal:8080` (on Linux add `--add-host=host.docker.internal:host-gateway` / `extra_hosts`).
- **Authentication**: every request must send `Authorization: Bearer <MCP_AUTH_TOKEN>` (or an OAuth access token, see [OAuth](#oauth-optional)); anything else gets `401`. Anyone holding the token can act with your Watchtower API key's scopes, so treat it like a password. The token travels in a header, so put TLS (a reverse proxy) in front if clients connect over the network. To rotate, set `MCP_AUTH_TOKEN=new,old`, update clients, then drop `old`. To keep the token out of the environment, mount it as a file and set `MCP_AUTH_TOKEN_FILE` (e.g. a Docker/compose secret at `/run/secrets/mcp_token`).
- `MCP_AUTH_DISABLED=true` turns authentication off. Use it only when an upstream reverse proxy already authenticates every request.
- Images are tagged `latest`, `sha-<commit>`, and `X.Y.Z` for `vX.Y.Z` releases. Pin a version tag for stability.

### Verify

```bash
curl -s http://127.0.0.1:8000/mcp \
  -H "Authorization: Bearer $MCP_AUTH_TOKEN" \
  -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

A JSON-RPC result containing `"name":"watchtower3d"` means the server is up (`401` means the token is missing or wrong). Then call the `ping` tool from your client to confirm Watchtower connectivity and the API key.

### Connect a client

Claude Code:

```bash
claude mcp add --transport http -s user watchtower3d http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer CHANGE_ME_generated_token"
```

Project `.mcp.json` (Claude Code expands `${VAR}` from your environment, so the token stays out of the file):

```json
{
  "mcpServers": {
    "watchtower3d": {
      "type": "http",
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer ${WATCHTOWER_MCP_TOKEN}" }
    }
  }
}
```

Claude Desktop (`claude_desktop_config.json`), via the `mcp-remote` bridge:

```json
{
  "mcpServers": {
    "watchtower3d": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8000/mcp",
               "--header", "Authorization:${AUTH_HEADER}"],
      "env": { "AUTH_HEADER": "Bearer CHANGE_ME_generated_token" }
    }
  }
}
```

### stdio via Docker (no long-running container)

Have the MCP client launch the container per session instead (no network listener, so no token needed):

```json
{
  "mcpServers": {
    "watchtower3d": {
      "command": "docker",
      "args": ["run", "-i", "--rm",
               "-e", "MCP_TRANSPORT=stdio",
               "-e", "WATCHTOWER_URL=http://192.168.1.50:8080",
               "-e", "WATCHTOWER_API_KEY=wt_your_32_hex_key",
               "ghcr.io/agreenbhm/watchtower3d-mcp:latest"]
    }
  }
}
```

## OAuth (optional)

Instead of, or alongside, the static token, the server can accept **OAuth 2.1 access tokens issued by your own OIDC identity provider** (Authentik, Keycloak, Authelia, Pocket ID, Entra ID, Auth0, ...). The MCP server never issues tokens or sees passwords. It:

- publishes [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728) Protected Resource Metadata at `/.well-known/oauth-protected-resource` naming your provider, and returns `401` with `WWW-Authenticate: Bearer resource_metadata="..."`, so MCP clients discover where to sign in;
- validates JWT access tokens: signature against the provider's JWKS (from OIDC discovery, cached and re-fetched on key rotation), plus issuer, audience, expiry, not-before, and optional required scopes. Only asymmetric algorithms are accepted (RS/PS/ES/EdDSA, never `HS*` or `none`).

Static tokens keep working when OAuth is enabled, so automation can use a token while people sign in with OAuth.

### 1. Set up the identity provider

1. Create an OAuth/OIDC client for the MCP client (for Claude Code: a public client with PKCE, or a confidential one). Add the redirect URI **`http://localhost:8080/callback`** (the port must match `callbackPort` below).
2. Make sure the provider issues **JWT access tokens** whose `aud` claim identifies this server. Opaque access tokens are not supported. By default the server expects `aud` to equal `MCP_OAUTH_RESOURCE_URL`. If your provider can't do that (many put the client ID in `aud`), set `MCP_OAUTH_AUDIENCE` to whatever it does put there. Prefer a dedicated audience/API identifier over a client ID that other apps also use: any valid token carrying an accepted audience, including an ID token for that client, gets in.
3. Optionally create a scope such as `mcp:tools` and require it with `MCP_OAUTH_REQUIRED_SCOPES`. Tokens without it get `403 insufficient_scope`.

### 2. Configure the server

```yaml
    environment:
      # ...WATCHTOWER_* as above
      MCP_OAUTH_ISSUER: https://auth.example.com/application/o/watchtower-mcp/
      MCP_OAUTH_RESOURCE_URL: https://watchtower3d-mcp.example.com/mcp
      # MCP_OAUTH_AUDIENCE: watchtower-mcp          # if aud is not the resource URL
      # MCP_OAUTH_REQUIRED_SCOPES: mcp:tools
      # MCP_AUTH_TOKEN: CHANGE_ME_generated_token   # optional: keep static-token access too
```

`MCP_OAUTH_ISSUER` must exactly match the `iss` your provider puts in tokens (copy it from `<issuer>/.well-known/openid-configuration`). `MCP_OAUTH_RESOURCE_URL` is the public URL clients connect to. Both must be `https` (except `localhost`). The container must be able to reach the provider over HTTPS. For a private CA, mount the CA bundle and set `SSL_CERT_FILE`.

Check it from a client machine:

```bash
curl -s https://watchtower3d-mcp.example.com/.well-known/oauth-protected-resource
```

### 3. Connect Claude Code

**Do not** also pass an `Authorization` header: when one is set, Claude Code uses it and never starts OAuth.

```bash
# Provider supports Dynamic Client Registration (e.g. Keycloak): nothing else needed
claude mcp add --transport http -s user watchtower3d https://watchtower3d-mcp.example.com/mcp

# Otherwise use the client you created (omit --client-secret for a public client)
claude mcp add --transport http -s user --client-id <client-id> --client-secret --callback-port 8080 \
  watchtower3d https://watchtower3d-mcp.example.com/mcp
```

If you require a scope, pin the requested scopes (Claude Code doesn't request everything the server advertises):

```bash
claude mcp add-json -s user watchtower3d '{"type":"http","url":"https://watchtower3d-mcp.example.com/mcp","oauth":{"clientId":"<client-id>","callbackPort":8080,"scopes":"openid mcp:tools"}}'
```

Then sign in with `/mcp` → **watchtower3d** → Authenticate, or `claude mcp login watchtower3d`.

> Claude Desktop / claude.ai custom connectors connect from Anthropic's cloud, so they need the MCP server (and your provider's token endpoint) reachable from the internet. For a LAN-only server use Claude Code, or `mcp-remote` with the static token as shown above.

## Configuration

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `WATCHTOWER_URL` | Yes | — | Base URL of your Watchtower instance (e.g. `http://192.168.1.50:8080`). `/api/public/v1` is appended automatically if omitted. |
| `WATCHTOWER_API_KEY` | Yes* | — | API key minted in Watchtower (**My Account → API Keys**, `wt_...`). (*Optional only for key-less `get_openapi_spec`.) |
| `WATCHTOWER_AUTH_MODE` | No | `bearer` | `bearer` (`Authorization: Bearer ...`) or `x-api-key` (`X-API-Key: ...`). |
| `WATCHTOWER_TIMEOUT` | No | `30` | HTTP timeout in seconds (`power_on`/`power_off` wait up to 15s for accessory plugs). |
| `WATCHTOWER_VERIFY_SSL` | No | `false` | TLS certificate verification for HTTPS Watchtower URLs. Off by default because most LAN installs use self-signed certs; set `true` if yours has a publicly trusted certificate. |
| `MCP_AUTH_TOKEN` | Yes (HTTP)* | — | Bearer token clients must send (`Authorization: Bearer ...`). Min 16 chars; comma-separate several for rotation. Not used for stdio. |
| `MCP_AUTH_TOKEN_FILE` | No | — | Read the token(s) from this file instead (Docker secrets). |
| `MCP_AUTH_DISABLED` | No | `false` | `true` disables HTTP authentication. Only behind an authenticating proxy. |
| `MCP_OAUTH_ISSUER` | No | — | OIDC issuer URL; enables OAuth. *With OAuth, `MCP_AUTH_TOKEN` becomes optional. |
| `MCP_OAUTH_RESOURCE_URL` | With OAuth | — | Public URL of this MCP endpoint (e.g. `https://mcp.example.com/mcp`). |
| `MCP_OAUTH_AUDIENCE` | No | resource URL | Accepted `aud` value(s), comma-separated. |
| `MCP_OAUTH_REQUIRED_SCOPES` | No | — | Scopes every OAuth token must carry (`scope` or `scp` claim). |
| `MCP_OAUTH_JWKS_URI` | No | from discovery | Override the provider's JWKS URL. |
| `MCP_OAUTH_ALGORITHMS` | No | RS/PS/ES/EdDSA | Allowed JWT signing algorithms. |
| `MCP_TRANSPORT` | No | `streamable-http` (Docker) / `stdio` (pip) | `stdio`, `streamable-http`, or `sse`. |
| `MCP_HOST` | No | `0.0.0.0` (Docker) / `127.0.0.1` (pip) | Bind address for HTTP transports. |
| `MCP_PORT` | No | `8000` | Bind port for HTTP transports. |

## Releases & Vulnerability Scanning

- **Release pipeline** ([`release.yml`](.github/workflows/release.yml)): every PR, push to `main` and `vX.Y.Z` tag runs tests, builds the image from a fresh base, and scans it with [Trivy](https://trivy.dev). Fixable HIGH/CRITICAL findings fail the build, and nothing is published. Pushes to `main` publish `:latest`; tags also publish `:X.Y.Z` / `:X.Y` and create a GitHub release.
- **Daily scan** ([`security.yml`](.github/workflows/security.yml), also runnable manually): scans the published `:latest`. If fixable HIGH/CRITICAL vulnerabilities are found, it upgrades the affected Python packages in `requirements.lock`, rebuilds on the latest base image with current Debian security updates, re-scans, then bumps the patch version, tags, and releases. If the rebuild is still vulnerable (e.g. the fix needs a version outside `pyproject.toml`'s ranges), it opens an issue instead.
- Findings are uploaded to the repository's **Security → Code scanning** tab.
- Runtime dependencies are pinned with hashes in `requirements.lock`. After changing dependencies in `pyproject.toml`, regenerate it:

  ```bash
  uv pip compile pyproject.toml --universal --python-version 3.12 --generate-hashes -o requirements.lock
  ```

## Building from Source

### Docker image

```bash
git clone https://github.com/agreenbhm/watchtower3d-mcp && cd watchtower3d-mcp
docker build -t watchtower3d-mcp .
docker run -d -p 127.0.0.1:8000:8000 --env-file .env watchtower3d-mcp
```

To build with compose, uncomment `build: .` in `docker-compose.yml` and run `docker compose up -d --build`.

### Python package

Requires Python 3.10+.

```bash
pip install --require-hashes -r requirements.lock && pip install --no-deps -e .   # or: pip install -e .
```

stdio client config:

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

Or serve Streamable HTTP:

```bash
MCP_AUTH_TOKEN=$(openssl rand -hex 32) watchtower3d-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

### Tests

No live Watchtower instance required (uses `httpx.MockTransport`):

```bash
python -m unittest discover -s tests -v
```

The source OpenAPI spec is in `docs/openapi.json`.
