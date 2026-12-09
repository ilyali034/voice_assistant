# syntax=docker/dockerfile:1
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Runtime dependencies for the Python backend. Voice/audio dependencies are
# intentionally excluded: the container runs in headless text mode.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-server.txt ./requirements-server.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements-server.txt

COPY core ./core

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('ASSISTANT_PORT', '8765') + '/health', timeout=3).read()" || exit 1

CMD ["python", "-m", "core.api.server"]
