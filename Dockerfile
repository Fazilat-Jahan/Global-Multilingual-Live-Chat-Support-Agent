FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY backend ./backend
COPY knowledge_base ./knowledge_base

RUN pip install --no-cache-dir -e .

EXPOSE 8000

# Spec 6.2: migrations run exactly once per deploy, in Railway's
# preDeployCommand (railway.toml) — never here, so a restart or a second
# replica never re-runs them. Local docker compose runs them via its own
# `command:` override.
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
