"""Static checks on repository files (no Docker daemon required)."""

import json
import re
from pathlib import Path

import pytest

from image_inspector.config import load_settings
from image_inspector.errors import ConfigError
from image_inspector.ocr.engine import MODEL_FILES

ROOT = Path(__file__).resolve().parent.parent

# Invisible and bidirectional control characters must never appear literally in source
# ("Trojan Source"); tests build them with chr() instead.
FORBIDDEN_SOURCE_CHARS = {
    0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
    0x2066, 0x2067, 0x2068, 0x2069, 0x00A0, 0xFEFF,
}  # fmt: skip


def _source_files() -> list[Path]:
    files = [*ROOT.glob("image_inspector/**/*.py"), *ROOT.glob("tests/**/*.py")]
    files += [
        ROOT / name
        for name in (
            "pyproject.toml",
            "compose.yaml",
            "docker/Dockerfile",
            "docker/fetch_verified.py",
        )
    ]
    return files


@pytest.mark.parametrize("path", _source_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_no_literal_invisible_or_bidi_characters(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    found = sorted({hex(ord(c)) for c in text if ord(c) in FORBIDDEN_SOURCE_CHARS})
    assert found == []


def test_gitignore_excludes_secrets() -> None:
    lines = (ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in lines
    assert ".env.*" in lines
    assert "!.env.example" in lines
    assert "secrets/" in lines


def _env_example() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values[key] = value
    return values


def test_env_example_contains_only_placeholders() -> None:
    values = _env_example()
    assert values["BOT_TOKEN"].startswith("REPLACE")
    assert values["PSEUDONYM_KEY"].startswith("REPLACE")


def test_env_example_documents_every_setting() -> None:
    text = (ROOT / ".env.example").read_text()
    from tests.conftest import SETTING_ENV_NAMES

    for name in SETTING_ENV_NAMES:
        assert re.search(rf"^#?\s*{name}=", text, re.MULTILINE), name


def test_env_example_fails_validation_until_edited(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in _env_example().items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    problems = "\n".join(info.value.problems)
    assert "BOT_TOKEN is still the placeholder" in problems
    assert "PSEUDONYM_KEY is still the placeholder" in problems


def test_configuration_reference_documents_every_setting() -> None:
    text = (ROOT / "docs" / "CONFIGURATION.md").read_text()
    from tests.conftest import SETTING_ENV_NAMES

    for name in SETTING_ENV_NAMES:
        assert f"`{name}`" in text, name


def test_dockerfile_runtime_is_non_root_and_secret_free() -> None:
    text = (ROOT / "docker" / "Dockerfile").read_text()
    runtime = text.split("FROM base AS runtime", 1)[1].split("FROM runtime AS test", 1)[0]
    assert "USER 10001:10001" in runtime
    assert re.search(r"python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}", text)
    assert "--require-hashes" in text
    instructions = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")]
    for line in instructions:
        upper = line.upper()
        if upper.startswith(("ENV ", "ARG ")):
            for word in ("TOKEN", "PSEUDONYM", "SECRET", "PASSWORD", "CERT"):
                assert word not in upper, line
        if upper.startswith(("COPY ", "ADD ")):
            assert ".env" not in line, line
            assert "secrets" not in line.lower(), line
    # The optional CA is only ever a BuildKit secret mount, never copied into a layer.
    assert "--mount=type=secret,id=build_ca,required=false" in text
    assert "ca-bundle" not in text
    # .dockerignore keeps secrets and the local environment out of the build context.
    dockerignore = (ROOT / ".dockerignore").read_text().splitlines()
    assert dockerignore[0] == "# Only what the image needs is sent to the build context."
    assert dockerignore[1] == "*"  # deny everything, then allow-list
    assert not any(line.startswith("!.env") or "secrets" in line for line in dockerignore)


def test_compose_security_settings() -> None:
    text = (ROOT / "compose.yaml").read_text()
    lines = [line.split("#", 1)[0].rstrip() for line in text.splitlines()]
    active = "\n".join(line for line in lines if line.strip())
    for required in (
        "init: true",
        "read_only: true",
        "no-new-privileges:true",
        "pids_limit:",
        "mem_limit:",
        "cpus:",
        "cap_drop:",
        "- ALL",
        'user: "10001:10001"',
    ):
        assert required in active, required
    # Private PID namespace: no `pid:` key at all (pid: host is forbidden).
    assert not re.search(r"^\s*pid\s*:", active, re.MULTILINE)
    assert "privileged" not in active
    assert "network_mode: host" not in active
    assert "ports:" not in active


# ------------------------------------------------------------------ model registry (Phase 3)

REGISTRY_FIELDS = {
    "name", "url", "size", "sha256", "license", "note", "version", "character_set",
    "code_license", "weight_license", "usage_restrictions", "redistribution",
    "conversion_provenance", "verified",
}  # fmt: skip


def test_model_manifest_is_committed_complete_and_matches_the_engine() -> None:
    manifest = json.loads((ROOT / "models" / "MANIFEST.json").read_text(encoding="utf-8"))
    entries = manifest["sources"] + manifest["models"]
    for entry in entries:
        assert entry["url"].startswith("https://")
        assert "/" not in entry["name"]
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        assert type(entry["size"]) is int
        assert entry["size"] > 0
    models = {e["name"]: e for e in manifest["models"]}
    # Exactly the files the engine loads (plus their licence text) are fetched.
    assert set(models) == {*MODEL_FILES, "LICENSE"}
    for name in MODEL_FILES:
        assert set(models[name]) == REGISTRY_FIELDS, name  # TD-17 registry fields
    assert {e["name"] for e in manifest["sources"]} == {
        "tesseract_5.3.4.orig.tar.gz",
        "leptonlib_1.86.0.orig.tar.gz",
    }


def test_models_dir_is_ignored_except_the_manifest() -> None:
    rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "models/*" in rules
    assert "!models/MANIFEST.json" in rules


def test_phase5_adds_no_model_or_ml_dependency() -> None:
    """Phase 5 ships the rules classifier only: no checkpoint, no ML runtime, no NumPy."""
    manifest = (ROOT / "models" / "MANIFEST.json").read_text(encoding="utf-8").lower()
    assert "clip" not in manifest
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    for package in ("onnxruntime", "torch", "numpy", "open-clip-torch", "transformers"):
        assert f'name = "{package}"' not in lock, package
    assert 'name = "opencv' not in lock
