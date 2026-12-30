# Multi-stage production Dockerfile for mcpX
FROM python:3.12-slim AS builder

WORKDIR /build
RUN pip install --no-cache-dir --upgrade pip build

COPY pyproject.toml README.md LICENSE ./
COPY mcpx ./mcpx
RUN pip wheel --no-cache-dir --wheel-dir /wheels ".[postgres,redis]"

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MCPX_HOST=0.0.0.0 \
    MCPX_PORT=8080 \
    MCPX_DATA_DIR=/data

RUN useradd --create-home --shell /bin/bash mcpx && \
    mkdir -p /data && chown -R mcpx:mcpx /data

WORKDIR /app
COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels

USER mcpx
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health')" || exit 1

CMD ["uvicorn", "mcpx.main:app", "--host", "0.0.0.0", "--port", "8080"]
