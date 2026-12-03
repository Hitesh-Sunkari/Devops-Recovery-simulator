# =============================================================================
# DevOps Recovery Simulator - Autonomous SRE Resilience Platform
# Dockerfile / Containerfile for Rootless Podman Execution
# =============================================================================
FROM python:3.12-slim-bookworm AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    HOST=0.0.0.0

WORKDIR /app

# Install minimal OS runtime dependencies (git for repo intelligence, curl for health checks)
RUN echo 'Acquire::ForceIPv4 "true";' > /etc/apt/apt.conf.d/99force-ipv4 && \
    apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt psutil

# Copy application source code, evaluation harness, and static assets
COPY main.py .
COPY src/ ./src/
COPY evaluation/ ./evaluation/
COPY deploy/ ./deploy/
COPY scripts/ ./scripts/

# Create non-root app user and required output directories
RUN mkdir -p /app/results /app/logs /app/data && \
    useradd -u 1000 -m appuser && \
    chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://127.0.0.1:8000/api/status || exit 1

ENTRYPOINT ["python", "main.py"]
CMD ["dashboard", "--no-browser", "--host", "0.0.0.0", "--port", "8000"]
