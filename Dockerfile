# syntax=docker/dockerfile:1

# Python 3.12 + uv. Dependencies are installed before copying source so edits
# to the app do not invalidate the dependency layer.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS deps

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    COS_ROOT=/app \
    COS_STATE_DIR=/app/state \
    COS_DB_PATH=/app/state/db/cos.db \
    COS_HERDR_BIN=herdr \
    COS_DEFAULT_AGENT_KIND=opencode

COPY --from=deps /app/.venv /app/.venv
COPY . .
RUN uv sync --frozen --no-dev \
    && mkdir -p state/messages state/results state/briefings state/memory state/evaluation state/proposals state/tool_runs \
    && chmod +x docker-entrypoint.sh

EXPOSE 8765

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["cos", "ui", "--host", "0.0.0.0", "--port", "8765"]
