"""Phase 4 integration: worker pipeline, protocol, safety boundary, runtime and memory."""

import ast
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from image_inspector.ocr.result import OcrResult
from image_inspector.pipeline import ocr_pipeline
from image_inspector.quality import analyse
from image_inspector.quality.result import (
    CHECKS,
    MAX_ISSUES,
    MAX_METRICS,
    MAX_REGIONS,
    QualityCheck,
    QualityIssue,
    QualityResult,
)
from image_inspector.security.validation import decode_and_sanitize
from image_inspector.workers import protocol
from tests.ocr_engine import ENGINE, requires_ocr_engine
from tests.support import images
from tests.support import quality_images as qi
from tests.support.ocr import make_result

JOB = "0123456789abcdef0123456789abcdef"
LIMITS = {"max_pixels": 40_000_000, "min_side": 32}
ROOT = Path(__file__).resolve().parents[1]


class FakeEngine:
    def __init__(self, result: OcrResult | None = None) -> None:
        self.result = result or make_result([[("سلام", 0.95)]])

    def recognise(self, image: Image.Image) -> OcrResult:
        return self.result


@pytest.fixture
def jpeg_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.bin"
    path.write_bytes(images.make_jpeg_with_exif((80, 40), 6))
    return path


# ------------------------------------------------------------------ worker pipeline


def test_pipeline_adds_quality_and_keeps_ocr(
    monkeypatch: pytest.MonkeyPatch, jpeg_file: Path
) -> None:
    engine = FakeEngine()
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", True)
    msg = ocr_pipeline.run(jpeg_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.ocr == engine.result
    assert msg.quality is not None
    assert msg.quality.status == "ok"
    # Same frame as the OCR result: the decoded, EXIF-corrected image.
    assert (msg.quality.image_width, msg.quality.image_height) == (40, 80)
    jpeg = msg.quality.outcome("jpeg")
    assert jpeg is not None
    assert jpeg.outcome != "not_applicable"
    assert jpeg.metrics["exact"] == 1.0
    assert jpeg.metrics["quality"] == 75
    assert protocol.decode_worker_message(protocol.encode_worker_message(msg)) == msg


def test_quality_disabled_sends_none(monkeypatch: pytest.MonkeyPatch, jpeg_file: Path) -> None:
    monkeypatch.setitem(ocr_pipeline._state, "engine", FakeEngine())
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", False)
    msg = ocr_pipeline.run(jpeg_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.quality is None
    assert msg.ocr is not None


def test_quality_failure_never_fails_the_job(
    monkeypatch: pytest.MonkeyPatch, jpeg_file: Path
) -> None:
    def boom(*args: object) -> QualityResult:
        raise MemoryError("pixels")

    engine = FakeEngine()
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", True)
    monkeypatch.setattr(ocr_pipeline, "analyse", boom)
    msg = ocr_pipeline.run(jpeg_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.ocr == engine.result
    assert msg.quality is not None
    assert msg.quality.status == "failed"
    assert msg.quality.checks == ()
    assert msg.quality.issues == ()


def test_image_is_closed_after_quality(monkeypatch: pytest.MonkeyPatch, jpeg_file: Path) -> None:
    seen: list[Image.Image] = []

    def spy(image: Image.Image, ocr: object, jpeg: object) -> QualityResult:
        seen.append(image)
        return analyse(image, None, None)

    monkeypatch.setitem(ocr_pipeline._state, "engine", FakeEngine())
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", True)
    monkeypatch.setattr(ocr_pipeline, "analyse", spy)
    ocr_pipeline.run(jpeg_file, JOB, LIMITS)
    assert len(seen) == 1
    with pytest.raises(ValueError, match="closed"):
        seen[0].load()  # closed: no pixels outlive the job


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_load_rejects_invalid_quality_option(value: object, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="quality"):
        ocr_pipeline.load({"quality_enabled": value, "tesseract_lib": str(tmp_path)})


def test_quality_option_is_not_an_engine_option() -> None:
    with pytest.raises(ValueError, match="invalid OCR option"):
        ocr_pipeline.config_from_options(
            {"tesseract_lib": "/x", "tessdata_dir": "/y", "quality_enabled": True}
        )


def test_settings_pass_the_quality_option() -> None:
    from image_inspector.config import Settings

    settings = Settings.model_construct(quality_enabled=False)
    assert settings.ocr_options()["quality_enabled"] is False
    assert Settings.model_construct().ocr_options()["quality_enabled"] is True


# ------------------------------------------------------------------ decoding


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "BMP", "TIFF"])
def test_non_jpeg_has_no_jpeg_estimate(fmt: str, tmp_path: Path) -> None:
    path = tmp_path / "in.bin"
    path.write_bytes(images.make_image(fmt, (64, 48)))
    assert decode_and_sanitize(path, max_pixels=10**7, min_side=8).jpeg is None


def test_jpeg_estimate_from_decoded_file(tmp_path: Path) -> None:
    import io

    buffer = io.BytesIO()
    qi.document((400, 500)).image.save(buffer, "JPEG", quality=25)
    path = tmp_path / "in.bin"
    path.write_bytes(buffer.getvalue())
    image = decode_and_sanitize(path, max_pixels=10**7, min_side=8)
    assert image.jpeg is not None
    assert (image.jpeg.quality, image.jpeg.exact) == (25, True)
    issue = analyse(image.image, None, image.jpeg).issue("jpeg_low_quality")
    assert issue is not None
    assert issue.severity == "high"


# ------------------------------------------------------------------ protocol


def _result_json(quality: QualityResult | None) -> dict[str, object]:
    meta = protocol.ImageMetadata("PNG", 100, 80, 100, 80, 0, False, 1, 1)
    msg = protocol.Result(JOB, meta, make_result([[("x", 0.9)]], width=100), quality)
    return json.loads(protocol.encode_worker_message(msg))  # type: ignore[no-any-return]


def test_result_without_quality_key_is_rejected() -> None:
    data = _result_json(None)
    del data["quality"]
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_worker_message(json.dumps(data).encode())


def test_result_with_invalid_quality_is_rejected_without_echo() -> None:
    data = _result_json(QualityResult.failed(100, 80, 1))
    data["quality"]["status"] = "secret text"  # type: ignore[index]
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.decode_worker_message(json.dumps(data).encode())
    assert "secret" not in str(info.value)


def test_maximal_quality_result_is_small() -> None:
    regions = tuple((i, i, i + 1, i + 1) for i in range(MAX_REGIONS))
    metrics = {f"metric_{i}": 123456.789 for i in range(MAX_METRICS)}
    checks = tuple(QualityCheck(c, "issue", None, metrics) for c in CHECKS)
    issue = QualityIssue("glare", "detected", "critical", 1.0, "glare_text", "glare",
                         regions, metrics)  # fmt: skip
    quality = QualityResult(1, "ok", 100, 80, checks, (issue,) * MAX_ISSUES, 10**6)
    size = len(json.dumps(quality.to_json()))
    assert size < 128 * 1024  # bounded; well inside MAX_MESSAGE_BYTES next to the OCR result
    data = _result_json(quality)
    assert protocol.decode_worker_message(json.dumps(data).encode()) is not None


# ------------------------------------------------------------------ safety boundary

_ALLOWED_IMPORTS = ("PIL", "image_inspector.quality", "image_inspector.ocr")
_STDLIB_OK = {"collections", "dataclasses", "math", "re", "time", "typing", "__future__"}


def test_quality_package_is_assessment_only() -> None:
    """quality/ cannot reach the bot, storage, workers, network, files or processes: it can
    neither send, store nor approve anything (financial safety, PHASE_4.md §7)."""
    for path in sorted((ROOT / "image_inspector" / "quality").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                assert top in _STDLIB_OK or name.startswith(_ALLOWED_IMPORTS), (path.name, name)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("open", "eval", "exec", "print"), path.name
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("save", "write_bytes", "write_text"), path.name


def test_result_carries_no_content() -> None:
    """Only keys, numbers and boxes: no pixels or text from the image."""
    doc = qi.document(page=205)
    image = qi.glare(doc.image, (0.5, 0.3))
    ocr = qi.ocr_for(image.size, doc.line_boxes)
    text = json.dumps(analyse(image, ocr).to_json())
    assert "TOTAL" not in text  # the OCR words
    assert all(ch.isascii() for ch in text)


# ------------------------------------------------------------------ runtime and memory


def test_runtime_on_12_megapixels() -> None:
    doc = qi.document((3000, 4000), text_size=64)
    image = qi.glare(qi.skew(doc.image, 4), (0.4, 0.4))
    ocr = qi.ocr_for(image.size, doc.line_boxes)
    analyse(image, ocr)  # warm-up (imports, font caches)
    started = time.perf_counter()
    result = analyse(image, ocr)
    elapsed = time.perf_counter() - started
    assert result.status == "ok"
    # Target 1.5 s (PHASE_4.md §5); the bound leaves room for slow CI machines.
    assert elapsed < 3.0, elapsed


_MEMORY_PROBE = """
import resource, sys
sys.path.insert(0, {root!r})
from PIL import Image
from image_inspector.quality import analyse
image = Image.new("RGB", (4000, 3000), (200, 200, 200))
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
analyse(image)
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print((after - before) // 1024)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="ru_maxrss in KiB on Linux")
def test_memory_growth_on_12_megapixels_is_bounded() -> None:
    out = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script
        [sys.executable, "-c", _MEMORY_PROBE.format(root=str(ROOT))],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    growth_mib = int(out.stdout.strip())
    # The image itself (36 MiB) is already resident; analysis works on <=1600 px copies.
    assert growth_mib < 200, growth_mib


# ------------------------------------------------------------------ real engine


@requires_ocr_engine
@pytest.mark.parametrize(
    ("name", "expected"),
    [("clean", set()), ("rotated", {"rotated"}), ("cropped", {"text_cut_at_edge"})],
)
def test_real_engine_pipeline(name: str, expected: set[str], tmp_path: Path) -> None:
    assert ENGINE is not None
    doc = qi.document(table=None)
    image = {
        "clean": doc.image,
        "rotated": qi.rotate_quarter(doc.image, 90),
        "cropped": qi.crop_side(doc.image, "right", 0.15),
    }[name]
    path = tmp_path / "in.bin"
    image.save(path, "PNG")
    ocr_pipeline.load({"tesseract_lib": str(ENGINE.lib), "tessdata_dir": str(ENGINE.tessdata)})
    try:
        msg = ocr_pipeline.run(path, JOB, LIMITS)
    finally:
        ocr_pipeline._state.clear()
    assert isinstance(msg, protocol.Result)
    assert msg.quality is not None
    assert {i.type for i in msg.quality.issues if i.status == "detected"} == expected
