# syntax=docker/dockerfile:1
#
# Image Inspector - Docker image (DeepSeek vision; the local OCR system is retired,
# see docs/phases/DEEPSEEK_MIGRATION.md).
#
# Stages:
#   base       Python 3.12 slim (Debian bookworm), pinned by digest.
#   deps       Virtual environment with the hash-locked runtime dependencies.
#   runtime    Minimal non-root image; entrypoint runs the Telegram bot (long polling).
#              `--self-check` runs one generated image through the image-preparation
#              worker and exits without contacting Telegram or DeepSeek (smoke test).
#   test       Runtime deps + dev deps + tests, run as the same non-root user.
#
# No secrets are passed at build time: BOT_TOKEN, PSEUDONYM_KEY and DEEPSEEK_API_KEY are
# provided at run time only (env_file). There is no OCR engine and no model file in the
# image. At run time the container reaches Telegram and the DeepSeek API only.
#
# Build from the repository root:
#   docker build -f docker/Dockerfile --target runtime -t image-inspector:deepseek .

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin app

# Optional build secret `build_ca`: a CA bundle for building behind a TLS-intercepting
# proxy (for example a corporate proxy). Secret mounts are never stored in image layers.
# Without it the build uses the image's default trust store.
FROM base AS deps
COPY requirements.lock /tmp/requirements.lock
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: \
        -r /tmp/requirements.lock \
 && rm /tmp/requirements.lock

FROM base AS runtime
COPY --from=deps /opt/venv /opt/venv
COPY --chown=root:root image_inspector /app/image_inspector
# /app/tmp is the default TEMP_ROOT inside the container. Compose mounts a tmpfs here;
# without Compose it is a directory owned by the app user (mode 0700).
# /app/data holds the SQLite database (pseudonymous settings and counters only).
# Compose mounts a named volume here.
RUN mkdir -p /app/tmp /app/data && chown 10001:10001 /app/tmp /app/data \
 && chmod 0700 /app/tmp /app/data
ENV PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    TEMP_ROOT=/app/tmp \
    DATA_DIR=/app/data
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["python", "-m", "image_inspector"]

FROM runtime AS test
USER root
COPY requirements-dev.lock /tmp/requirements-dev.lock
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export PIP_CERT=/run/secrets/build_ca; fi \
 && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: \
        -r /tmp/requirements-dev.lock \
 && rm /tmp/requirements-dev.lock
COPY --chown=root:root pyproject.toml /app/pyproject.toml
COPY --chown=root:root tests /app/tests
ENV APP_ENV=test \
    HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis \
    COVERAGE_FILE=/tmp/.coverage
USER 10001:10001
# Tests write only to pytest's temp dir (under /tmp) and need no secrets.
ENTRYPOINT ["python", "-m", "pytest", "-p", "no:cacheprovider"]
