# syntax=docker/dockerfile:1
#
# Image Inspector - Docker image (Phase 3: bot core, worker supervision, local OCR).
#
# Stages:
#   base       Python 3.12 slim (Debian bookworm), pinned by digest.
#   deps       Virtual environment with the hash-locked runtime dependencies.
#   fetch      Downloads the Tesseract/Leptonica source tarballs and the OCR models
#              listed in models/MANIFEST.json; each file's size and SHA-256 is verified
#              (docker/fetch_verified.py) or the build fails.
#   tesseract  Builds Leptonica 1.86.0 + Tesseract 5.3.4 from those tarballs, minimal
#              (no image codecs, no network code; docker/build_tesseract.sh). The
#              compiler toolchain stays in this stage; only the two libraries are copied.
#   runtime    Minimal non-root image; entrypoint runs the Telegram bot (long polling).
#              `--self-check` runs one generated image through the workers (including
#              OCR) and exits without contacting Telegram (smoke test).
#   test       Runtime deps + dev deps + tests, run as the same non-root user. The real
#              OCR engine tests run here against /opt/tesseract.
#
# No secrets are passed at build time. Nothing is downloaded at run time: the models are
# baked into the image, and the container needs no network access except to Telegram.
#
# Build from the repository root:
#   docker build -f docker/Dockerfile --target runtime -t image-inspector:phase3 .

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

FROM base AS fetch
COPY models/MANIFEST.json docker/fetch_verified.py /fetch/
RUN --mount=type=secret,id=build_ca,required=false \
    if [ -s /run/secrets/build_ca ]; then export FETCH_CAFILE=/run/secrets/build_ca; fi \
 && python -I /fetch/fetch_verified.py /fetch/MANIFEST.json sources /fetch/src \
 && python -I /fetch/fetch_verified.py /fetch/MANIFEST.json models /fetch/tessdata

FROM base AS tesseract
# Build tools only (Debian packages, bookworm, fetched over HTTPS); none of them reaches
# the runtime image.
RUN --mount=type=secret,id=build_ca,required=false,mode=0444 \
    sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
 && CA=; if [ -s /run/secrets/build_ca ]; then CA=-oAcquire::https::CAInfo=/run/secrets/build_ca; fi \
 && apt-get $CA update \
 && apt-get $CA install -y --no-install-recommends g++ cmake ninja-build pkg-config \
 && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /fetch/src /build
COPY docker/build_tesseract.sh /build/
RUN sh /build/build_tesseract.sh /build /opt/tesseract \
 && mkdir /opt/tesseract/licenses \
 && cp /build/tesseract-5.3.4/LICENSE /opt/tesseract/licenses/tesseract-LICENSE \
 && cp /build/leptonica-1.86.0/leptonica-license.txt /opt/tesseract/licenses/leptonica-LICENSE \
 && cd /opt/tesseract/lib \
 && ln -s libtesseract.so.5.3.4 libtesseract.so.5 \
 && rm -rf /opt/tesseract/include /opt/tesseract/lib/cmake /opt/tesseract/lib/pkgconfig \
        /opt/tesseract/bin /opt/tesseract/share \
 && strip --strip-unneeded /opt/tesseract/lib/libtesseract.so.5.3.4 \
        /opt/tesseract/lib/libleptonica.so.6.0.0

FROM base AS runtime
COPY --from=deps /opt/venv /opt/venv
# OCR engine (Apache-2.0 / BSD-2-Clause) and models (Apache-2.0), read-only, root-owned.
# libstdc++ and libgcc_s come from the base image (GCC Runtime Library Exception).
COPY --from=tesseract --chown=root:root /opt/tesseract/lib /opt/tesseract/lib
COPY --from=tesseract --chown=root:root /opt/tesseract/licenses /opt/tesseract/licenses
COPY --from=fetch --chown=root:root /fetch/tessdata /opt/tesseract/tessdata
COPY --chown=root:root image_inspector /app/image_inspector
# /app/tmp is the default TEMP_ROOT inside the container. Compose mounts a tmpfs here;
# without Compose it is a directory owned by the app user (mode 0700).
# /app/data holds the SQLite database (pseudonymous settings and counters only).
# Compose mounts a named volume here.
RUN mkdir -p /app/tmp /app/data && chown 10001:10001 /app/tmp /app/data \
 && chmod 0700 /app/tmp /app/data
ENV PATH=/opt/venv/bin:$PATH \
    APP_ENV=production \
    OCR_TESSERACT_LIB=/opt/tesseract/lib/libtesseract.so.5 \
    OCR_TESSDATA_DIR=/opt/tesseract/tessdata \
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
