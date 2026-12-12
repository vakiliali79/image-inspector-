"""Least-privilege layout of compose.yaml for secure storage (P15 step 4).

Parsed with ``docker compose config`` (skipped where the Docker CLI is missing), so the
checks see the file exactly as Compose does, profiles and interpolation included.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
DIGEST_PREFIX = "quay.io/openbao/openbao@sha256:"


def compose(*profiles: str, fmt: str = "json") -> Any:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker CLI not available")
    args = [docker, "compose", "--env-file", os.devnull]
    for profile in profiles:
        args += ["--profile", profile]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_CONFIG")}
    result = subprocess.run(  # noqa: S603 - fixed arguments
        [*args, "config", "--format", fmt],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    if result.returncode != 0 and "unknown flag" in result.stderr:
        pytest.skip("docker compose plugin not available")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if fmt == "json" else result.stdout


def groups(service: dict[str, Any]) -> set[str]:
    return {str(g) for g in service.get("group_add", [])}


def secrets(service: dict[str, Any]) -> set[str]:
    return {s["source"] for s in service.get("secrets", [])}


def test_default_start_has_no_key_holder_and_storage_off() -> None:
    services = compose()["services"]
    assert set(services) == {"bot", "api"}
    for name in ("bot", "api"):
        env = services[name]["environment"]
        assert "STORAGE_ENABLED" not in env  # only from .env, default false
        assert env.get("DATA_READ_GID") in ("", None)  # permissions unchanged by default
        assert not secrets(services[name])


def test_storage_profile_least_privilege() -> None:
    services = compose("kms", "storage", "restore")["services"]
    kh = services["keyholder"]
    assert kh["user"] == "10003:10003"
    assert kh["network_mode"] == "none"
    assert kh["read_only"] is True
    assert kh["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in kh["security_opt"]
    # Core dumps off. The JSON form drops zero values, so read the YAML form.
    rendered = compose("storage", "restore", fmt="yaml")
    assert rendered.count("core:\n        soft: 0\n        hard: 0") == 2  # keyholder, restore
    assert secrets(kh) == {"kms_credential"}
    assert groups(kh) == {"10010", "10020", "10030", "10040"}
    data = next(v for v in kh["volumes"] if v["target"] == "/app/data")
    assert data["read_only"] is True
    assert kh["environment"]["KEYHOLDER_ALLOWED_UIDS"] == "10001"
    assert kh["environment"]["KMS_BACKEND"] == "openbao"

    # The bot and the API: no KMS credential, no OpenBao socket, no credential group.
    for name in ("bot", "api"):
        svc = services[name]
        assert not secrets(svc)
        assert groups(svc) == {"10020", "10030"}
        assert all(v["source"] != "openbao-run" for v in svc["volumes"])
        assert svc["user"] == "10001:10001"
    # The reaper keeps its own token only.
    assert secrets(services["reaper"]) == {"reaper_token"}
    assert groups(services["reaper"]) == {"10010"}
    # The restore tool: the database owner's user, the KMS credential, no network.
    restore = services["restore"]
    assert restore["user"] == "10001:10001"
    assert restore["network_mode"] == "none"
    assert secrets(restore) == {"kms_credential"}
    assert restore.get("restart") == "no"
    # Only the API publishes a port.
    assert [n for n, s in services.items() if s.get("ports")] == ["api"]


def test_external_images_are_pinned_by_digest() -> None:
    services = compose("kms", "storage", "restore")["services"]
    for name, svc in services.items():
        image = svc["image"]
        if image.startswith("image-inspector:"):
            continue  # built locally from docker/Dockerfile (its bases are pinned)
        assert image.startswith(DIGEST_PREFIX), name
