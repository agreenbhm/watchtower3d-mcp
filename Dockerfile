FROM python:3.12-slim AS build
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    MCP_TRANSPORT=streamable-http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000
COPY --from=build /install /usr/local
RUN useradd -r -u 10001 -s /usr/sbin/nologin mcp
USER mcp
EXPOSE 8000
ENTRYPOINT ["watchtower3d-mcp"]
