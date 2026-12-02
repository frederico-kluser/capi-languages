# Optional local CAPT service (ROADMAP §7 T6.4, §3.2).
#
# The service is opt-in (`docker compose --profile capt up -d`) and disabled in
# the backend until `capt_local` is enabled.  CPU inference is enough: torch and
# the wav2vec2 weights make this image large (~3 GB), which is why it is not
# part of the default profile.
#
#   docker build -t ep-capt-local:local services/capt-local
#
# The model weights are NOT baked in: the first real request downloads
# facebook/wav2vec2-lv-60-espeak-cv-ft (~1.2 GB, Apache-2.0) into the Hugging
# Face cache, mounted as a volume by the compose override.  espeak-ng is a
# system package (GPL-3.0-or-later) and is required by the G2P wrapper.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EP_CAPT_LOCAL_HOST=0.0.0.0 \
    EP_CAPT_LOCAL_PORT=8100

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends espeak-ng libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r requirements.txt

COPY pyproject.toml ./
COPY capt_local ./capt_local
RUN python -m pip install --no-cache-dir --no-deps .

# 8100 is the documented default port (capt_local/config.py); the compose
# override publishes it on the loopback only.
EXPOSE 8100

CMD ["capt-local"]
