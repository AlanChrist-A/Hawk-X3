# =============================================================================
# Dockerfile - container image for the UPI Switch Simulator.
#
# What this file does: builds a small Python image that runs src/hawk/switch with uvicorn.
# Build context: the src/ folder (compose.yaml and the Java tests both use it), so the
#   paths below start at src/.
# Who uses it: compose.yaml (service "switch") and the ledger's Java tests (Testcontainers
#   builds it on the fly with ImageFromDockerfile).
# Safe to change: library versions, together with uv.lock (keep them equal).
# =============================================================================

# CHANGE ME: Python base image. "slim" = Debian with only the basics, so the image stays small.
# Dec 23, 2026: 3.12.10 -> 3.12.16, because the old image had 33 security updates waiting.
FROM python:3.12.16-slim

# Don't write .pyc files and don't buffer logs, so log lines appear immediately in `docker logs`.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# Exact library versions, the same as uv.lock. No cache = smaller image.
RUN pip install --no-cache-dir fastapi==0.165.0 uvicorn==0.55.0 httpx==0.29.0 "psycopg[binary]==3.3.9"

# Only the code the switch needs: the package marker and the switch itself.
WORKDIR /app
COPY hawk/__init__.py /app/hawk/__init__.py
COPY hawk/switch /app/hawk/switch

# CAREFUL: run as a normal user, not root, so a bug in the switch cannot change the image.
RUN useradd --create-home switch
USER switch

# The switch listens on 8090 inside the container.
EXPOSE 8090

# --factory: uvicorn calls create_app() to build the app. 0.0.0.0 = accept connections from outside the container.
CMD ["uvicorn", "hawk.switch.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8090"]
