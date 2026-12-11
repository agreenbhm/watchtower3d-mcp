FROM python:3.12-slim AS build
WORKDIR /app
# Pinned, hash-verified runtime dependencies (regenerate with: uv pip compile pyproject.toml
# --universal --python-version 3.12 --generate-hashes -o requirements.lock)
COPY requirements.lock ./
RUN pip install --no-cache-dir --prefix=/install --require-hashes -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install --no-deps .

FROM python:3.12-slim
ARG VERSION=dev
LABEL org.opencontainers.image.title="watchtower3d-mcp" \
      org.opencontainers.image.version="${VERSION}"
# Pick up Debian security fixes newer than the base image, and drop pip
# (not needed at runtime; removes it from the attack surface and scan results).
RUN apt-get update --error-on=any \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip
ENV PYTHONUNBUFFERED=1 \
    MCP_TRANSPORT=streamable-http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000
COPY --from=build /install /usr/local
RUN useradd -r -u 10001 -s /usr/sbin/nologin mcp
USER mcp
EXPOSE 8000
ENTRYPOINT ["watchtower3d-mcp"]
