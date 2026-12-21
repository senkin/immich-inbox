# Immich Inbox in a container.  See docker-compose.yml for the easy way to run it.
#
#   docker build -t immich-inbox .
#
ARG BASE=python:3.13-slim
FROM ${BASE}

# exiftool reads dates, cameras and GPS; ffmpeg makes video thumbnails
RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl ffmpeg \
 && rm -rf /var/lib/apt/lists/*

# Pillow for thumbnails; pillow-heif for HEIC photos where a wheel exists for the platform
RUN python3 -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir "pillow>=9" \
 && (/opt/venv/bin/pip install --no-cache-dir --only-binary=:all: "pillow-heif>=0.10" \
     || echo "pillow-heif is not available here: HEIC photos will use their embedded previews")

COPY immich_inbox.py /app/
COPY web /app/web

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp \
    INBOX_IN_CONTAINER=1 \
    INBOX_PORT=8770 \
    INBOX_HOST=0.0.0.0

EXPOSE 8770
# Runs as any user: pick the owner of your photo folders with `user:` (compose) or `--user` (docker run)
USER 1000:1000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python3", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('INBOX_PORT', '8770'), timeout=4)"]
ENTRYPOINT ["python3", "/app/immich_inbox.py"]
