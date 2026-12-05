# syntax=docker/dockerfile:1.7
# Build context: repository root (needs agents/ as well as backend/).
FROM python:3.13.11-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
# Optional extra CA (only for build hosts behind a TLS-inspecting proxy). Not present in normal builds and
# never copied into the image: --secret id=extra_ca,src=/path/ca.crt
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --extra hermes --no-install-project
COPY backend/app ./app

FROM python:3.13.11-slim-bookworm AS runtime
RUN groupadd --system --gid 10001 prcuisa \
 && useradd --system --uid 10001 --gid prcuisa --home-dir /app --shell /usr/sbin/nologin prcuisa \
 && mkdir -p /data/hermes && chown -R prcuisa:prcuisa /data
WORKDIR /app
COPY --from=build --chown=prcuisa:prcuisa /app /app
COPY --chown=prcuisa:prcuisa agents /agents
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    AGENTS_DIR=/agents HERMES_HOME=/data/hermes
USER prcuisa
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live',timeout=3).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
