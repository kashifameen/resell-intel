FROM python:3.12-slim

ARG APP_GIT_SHA=dev

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_GIT_SHA=${APP_GIT_SHA}

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl rsync openssh-client \
    && rm -rf /var/lib/apt/lists/*

# exact versions with their fingerprints: a library that was tampered with, or a surprise update, does not get in.
# To take newer ones, run ./update_libraries.sh, then the tests
COPY requirements.lock .
RUN pip install --require-hashes -r requirements.lock

COPY app ./app

RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
