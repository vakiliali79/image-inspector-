# Image Inspector - local developer commands.
# Requires uv (https://docs.astral.sh/uv/) and Python 3.12.

PYTHON ?= python3.12
UV ?= uv
IMAGE ?= image-inspector:deepseek

.PHONY: help sync lock lock-check lint format typecheck test check run self-check docker-build docker-test docker-run compose-config clean

help:
	@echo "sync           install pinned runtime + dev dependencies into .venv"
	@echo "lock           re-resolve uv.lock and regenerate requirements*.lock (hashes)"
	@echo "lock-check     fail if requirements*.lock are out of sync with uv.lock"
	@echo "lint           ruff lint + format check"
	@echo "typecheck      mypy (strict)"
	@echo "test           pytest with coverage"
	@echo "check          lock-check + lint + typecheck + test (CI-style gate)"
	@echo "run            run the Telegram bot with ./.env (long polling)"
	@echo "self-check     start workers, process one generated image, stop (no Telegram)"
	@echo "docker-build   build the runtime image"
	@echo "docker-test    build the test image, run the suite as a non-root user, then the"
	@echo "               host-side container bot-kill test"
	@echo "docker-run     run the runtime image with ./.env, read-only, as in compose.yaml"
	@echo "compose-config validate compose.yaml"

sync:
	$(UV) sync --python $(PYTHON) --frozen

lock:
	$(UV) lock --python $(PYTHON)
	$(UV) export --no-dev --format requirements-txt --frozen --no-header -o requirements.lock
	$(UV) export --format requirements-txt --frozen --no-header -o requirements-dev.lock

lock-check:
	@$(UV) export --no-dev --format requirements-txt --frozen --no-header | diff -q - requirements.lock >/dev/null \
		|| (echo "requirements.lock is out of sync: run 'make lock'" && exit 1)
	@$(UV) export --format requirements-txt --frozen --no-header | diff -q - requirements-dev.lock >/dev/null \
		|| (echo "requirements-dev.lock is out of sync: run 'make lock'" && exit 1)
	@echo "lock files in sync"

lint:
	$(UV) run --frozen ruff check .
	$(UV) run --frozen ruff format --check .

format:
	$(UV) run --frozen ruff format .
	$(UV) run --frozen ruff check --fix .

typecheck:
	$(UV) run --frozen mypy

test:
	$(UV) run --frozen pytest --cov --cov-report=term-missing

check: lock-check lint typecheck test

run:
	$(UV) run --frozen --env-file .env python -m image_inspector

self-check:
	$(UV) run --frozen --env-file .env python -m image_inspector --self-check

docker-build:
	docker build -f docker/Dockerfile --target runtime -t $(IMAGE) .

docker-test:
	docker build -f docker/Dockerfile --target test -t $(IMAGE)-test .
	docker run --rm --read-only --tmpfs /tmp:rw,size=256m $(IMAGE)-test
	II_TEST_IMAGE=$(IMAGE)-test $(UV) run --frozen pytest -q -rs -s tests/test_container_containment.py

docker-run:
	docker run --rm --init --read-only --cap-drop ALL --security-opt no-new-privileges:true \
		--pids-limit 64 --tmpfs /app/tmp:rw,noexec,nosuid,nodev,size=256m,mode=0700,uid=10001,gid=10001 \
		--env-file .env -e APP_ENV=production -e TEMP_ROOT=/app/tmp \
		-e DATA_DIR=/app/data -v image-inspector-data:/app/data $(IMAGE)

compose-config:
	docker compose config --quiet && echo "compose.yaml is valid"

clean:
	rm -rf .mypy_cache .ruff_cache .pytest_cache .hypothesis .coverage htmlcov
