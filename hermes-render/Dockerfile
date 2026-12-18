# Hermes Agent — slim Render free-tier image
# Official image ships Node + Chromium + FFmpeg (gateway idle ~300MB, browser
# tools need >=2GB). Render free = 512MB RAM / 0.1 CPU, so this image is
# Python-only: no browser tools, no Node, no TTS extras.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    # --- memory tuning for 512MB ---
    PYTHONMALLOC=malloc \
    MALLOC_ARENA_MAX=2 \
    MALLOC_TRIM_THRESHOLD_=65536 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    TOKENIZERS_PARALLELISM=false \
    HERMES_HOME=/opt/data \
    HOME=/opt/data

# git: pip VCS install + Hermes skills; rclone: Google Drive state sync;
# ripgrep: Hermes file search tool (small, worth it).
RUN apt-get update && apt-get install -y --no-install-recommends \
        git ca-certificates ripgrep rclone procps \
    && rm -rf /var/lib/apt/lists/*

# Install Hermes core + messaging extra only (Telegram/Discord/Slack).
# Deliberately NOT installed: browser/playwright, tts, image, matrix, modal.
ARG HERMES_REF=main
RUN pip install --no-cache-dir \
    "hermes-agent[messaging] @ git+https://github.com/NousResearch/hermes-agent.git@${HERMES_REF}" \
    && python -c "import hermes_cli"

WORKDIR /app
COPY wrapper.py /app/wrapper.py
RUN mkdir -p /opt/data && useradd -m -d /opt/data hermes && chown -R hermes:hermes /opt/data /app
USER hermes

# Render injects $PORT; wrapper binds it for health/keep-alive traffic.
CMD ["python", "/app/wrapper.py"]
