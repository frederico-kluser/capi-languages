# Worker image of the voice-engine (ROADMAP T3.3, §3.3, §2.4).
#
# Build from the repository root, because the worker needs the generated
# providers table and the local llm_router package:
#
#   docker build -f infra/livekit/Dockerfile -t ep-voice-engine:dev .
#
# Deploy to LiveKit Cloud with the commands of infra/livekit/deploy.steps.yaml.
# No secret is ever baked into this image: every credential arrives as an
# environment variable (see worker.env.example.yaml).

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EP_PROVIDERS_CONFIG=/app/config/providers.yaml

WORKDIR /app

# --- dependencies ----------------------------------------------------------
# Pipecat pulls ONNX Runtime (Silero VAD + Smart Turn), which needs libGL and
# libgomp on a slim base; install the runtime pieces before the wheels.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

COPY services/voice-engine/requirements.txt /app/services/voice-engine/requirements.txt
RUN python -m pip install -r /app/services/voice-engine/requirements.txt

# --- monorepo packages -----------------------------------------------------
COPY packages/llm_router /app/packages/llm_router
RUN python -m pip install --no-deps /app/packages/llm_router

COPY services/voice-engine /app/services/voice-engine
RUN python -m pip install --no-deps /app/services/voice-engine

# The catalog of provider profiles is *generated* from ROADMAP §3.6 (T1.1): the
# image only reads it. Regenerate with `python scripts/roadmap_sync.py --write`
# before building if the profile ids changed.
COPY config/providers.yaml /app/config/providers.yaml

# --- runtime ---------------------------------------------------------------
# The LiveKit CLI expects the worker to be started by the SDK CLI; the module
# entrypoint calls `agents.cli.run_app` (voice_engine/app.py).
RUN useradd --create-home --uid 10001 worker && chown -R worker:worker /app
USER worker

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import voice_engine.app" || exit 1

ENTRYPOINT ["python", "-m", "voice_engine.app"]
CMD ["start"]
