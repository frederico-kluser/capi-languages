# Deployment image of the english-project backend (ROADMAP §7 T9.2, §3.2).
#
# The upstream `backend/Dockerfile` builds the FreeLingo backend without the
# extension dependencies; the fork needs both, plus the generated `config/` and
# `content/` trees.  This image is the one `docker-compose.override.yml` builds
# for the `backend` and `workers` services:
#
#   docker build -f infra/docker/backend.Dockerfile -t ep-backend:local .
#
# Build context = repository ROOT (it copies `backend/` and `packages/`).  The
# generated configuration and pedagogical content are mounted read-only at
# `/config` and `/content` (see the override), so a `roadmap_sync --write` on
# the host reaches the container without a rebuild; `EP_REPO_ROOT=/` makes
# `app.ext.core.settings.repo_root` resolve them there.
#
# No credential is baked into this image: everything arrives through the
# compose `.env`/environment (ROADMAP §3.1, rule 6).
FROM python:3.14.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EP_REPO_ROOT=/

WORKDIR /app

# libpq for asyncpg/psycopg, gcc for the wheels built from source, and the
# PostgreSQL client so an operator can run pg_dump/psql inside the container.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc libpq-dev postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# --- upstream runtime ------------------------------------------------------
COPY backend/requirements.txt backend/constraints.txt ./
RUN python -m pip install --no-cache-dir pip==26.2.2 \
    && python -m pip install --no-cache-dir -r requirements.txt

# --- extension runtime (ROADMAP §3.9) --------------------------------------
COPY backend/requirements-ext.txt ./
RUN python -m pip install --no-cache-dir -r requirements-ext.txt

# --- the code --------------------------------------------------------------
COPY backend/ .
# The extension imports llm_router lazily; installing it keeps the profile
# routes and the tutor working instead of failing at request time.
COPY packages/llm_router /app/packages/llm_router
RUN python -m pip install --no-cache-dir --no-deps /app/packages/llm_router

# The upstream compose command runs `alembic -c /app/alembic.ini upgrade head`
# (the `ep` schema migration is part of the fork), so alembic/ and alembic.ini
# stay in the image with the upstream layout.
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
