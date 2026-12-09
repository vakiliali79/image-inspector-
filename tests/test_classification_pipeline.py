"""Phase 5 integration: worker pipeline, failure isolation, protocol, privacy, safety
boundary, runtime and memory, and the real OCR engine."""

import ast
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from image_inspector.classify import ClassificationResult, classify
from image_inspector.classify.result import CLASSES, MAX_ALTERNATIVES, MAX_REASONS, REASONS
from image_inspector.ocr.result import OcrResult
from image_inspector.pipeline import ocr_pipeline
from image_inspector.quality.result import QualityResult
from image_inspector.workers import protocol
from tests.ocr_engine import ENGINE, requires_ocr_engine
from tests.support import class_images as ci
from tests.support import images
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
def png_file(tmp_path: Path) -> Path:
    path = tmp_path / "in.bin"
    ci.screenshot(4).image.save(path, "PNG")
    return path


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    engine = FakeEngine()
    monkeypatch.setitem(ocr_pipeline._state, "engine", engine)
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", True)
    monkeypatch.setitem(ocr_pipeline._classification_enabled, "value", True)
    return engine


# ------------------------------------------------------------------ worker pipeline


def test_pipeline_adds_classification_after_ocr_and_quality(
    enabled: FakeEngine, png_file: Path
) -> None:
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.ocr == enabled.result
    assert msg.quality is not None
    assert msg.quality.status == "ok"
    assert msg.classification is not None
    assert msg.classification.status == "ok"
    assert msg.classification.mode == "rules"
    assert protocol.decode_worker_message(protocol.encode_worker_message(msg)) == msg


def test_classification_disabled_sends_none(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ocr_pipeline._classification_enabled, "value", False)
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.classification is None
    assert msg.quality is not None  # the other stages are unaffected


def test_classification_runs_without_quality(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(ocr_pipeline._quality_enabled, "value", False)
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.quality is None
    assert msg.classification is not None
    assert msg.classification.status == "ok"


@pytest.mark.parametrize("error", [MemoryError("pixels"), ValueError("x"), ZeroDivisionError()])
def test_classifier_failure_never_fails_the_job_or_hides_ocr(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def boom(*args: object) -> ClassificationResult:
        raise error

    monkeypatch.setattr(ocr_pipeline, "classify", boom)
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.ocr == enabled.result
    assert msg.quality is not None
    assert msg.quality.status == "ok"
    assert msg.classification is not None
    assert msg.classification.status == "failed"
    assert msg.classification.label == "unknown"
    assert not msg.classification.decided
    assert protocol.decode_worker_message(protocol.encode_worker_message(msg)) == msg


def test_quality_failure_still_classifies(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object) -> QualityResult:
        raise MemoryError

    monkeypatch.setattr(ocr_pipeline, "analyse", boom)
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.quality is not None
    assert msg.quality.status == "failed"
    assert msg.classification is not None
    assert msg.classification.status == "ok"


def test_ocr_failure_is_still_an_ocr_error(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(ocr_pipeline, "classify", lambda *a: calls.append(a))

    def fail(image: Image.Image) -> OcrResult:
        raise RuntimeError

    monkeypatch.setattr(enabled, "recognise", fail)
    msg = ocr_pipeline.run(png_file, JOB, LIMITS)
    assert isinstance(msg, protocol.Error)
    assert calls == []  # nothing classified after a failed OCR


def test_image_is_closed_after_classification(
    enabled: FakeEngine, png_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Image.Image] = []

    def spy(image: Image.Image, ocr: object, quality: object) -> ClassificationResult:
        seen.append(image)
        return classify(image)

    monkeypatch.setattr(ocr_pipeline, "classify", spy)
    ocr_pipeline.run(png_file, JOB, LIMITS)
    assert len(seen) == 1
    with pytest.raises(ValueError, match="closed"):
        seen[0].load()  # closed: no pixels outlive the job


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_load_rejects_invalid_classification_option(value: object, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="classification"):
        ocr_pipeline.load({"classification_enabled": value, "tesseract_lib": str(tmp_path)})


def test_classification_option_is_not_an_engine_option() -> None:
    with pytest.raises(ValueError, match="invalid OCR option"):
        ocr_pipeline.config_from_options(
            {"tesseract_lib": "/x", "tessdata_dir": "/y", "classification_enabled": True}
        )


def test_settings_pass_the_classification_option() -> None:
    from image_inspector.config import Settings

    off = Settings.model_construct(classification_enabled=False)
    assert off.ocr_options()["classification_enabled"] is False
    assert Settings.model_construct().ocr_options()["classification_enabled"] is True
    no_ocr = Settings.model_construct(ocr_enabled=False)
    assert no_ocr.public_summary()["classification_enabled"] is False


# ------------------------------------------------------------------ protocol


def _result_json(classification: ClassificationResult | None) -> dict[str, object]:
    meta = protocol.ImageMetadata("PNG", 100, 80, 100, 80, 0, False, 1, 1)
    ocr = make_result([[("x", 0.9)]], width=100)
    msg = protocol.Result(JOB, meta, ocr, None, classification)
    return json.loads(protocol.encode_worker_message(msg))  # type: ignore[no-any-return]


def test_result_without_classification_key_is_rejected() -> None:
    data = _result_json(None)
    del data["classification"]
    with pytest.raises(protocol.ProtocolError):
        protocol.decode_worker_message(json.dumps(data).encode())


def test_result_with_invalid_classification_is_rejected_without_echo() -> None:
    data = _result_json(ClassificationResult.failed(1))
    data["classification"]["label"] = "secret text"  # type: ignore[index]
    with pytest.raises(protocol.ProtocolError) as info:
        protocol.decode_worker_message(json.dumps(data).encode())
    assert "secret" not in str(info.value)


def test_maximal_classification_result_is_small() -> None:
    result = classify(ci.invoice(1).image, ci.ocr_for(ci.invoice(1)))
    big = ClassificationResult(
        1,
        "ok",
        "rules",
        "document",
        1.0,
        dict.fromkeys(CLASSES, 1.0),
        tuple(c for c in CLASSES if c != "document")[:MAX_ALTERNATIVES],
        tuple(sorted(REASONS))[:MAX_REASONS],
        {k: 123456.789 for k in result.features},
        10**6,
    )
    assert len(json.dumps(big.to_json())) < 4096
    assert protocol.decode_worker_message(json.dumps(_result_json(big)).encode()) is not None


# ------------------------------------------------------------------ privacy and safety


def test_result_carries_no_text() -> None:
    """Keys and numbers only: no OCR words, card numbers or amounts from the image."""
    sample = ci.invoice(2)
    sample.rows.append(((10, 10, 300, 40), ["4111111111111111", "SECRETNAME"]))
    text = json.dumps(classify(sample.image, ci.ocr_for(sample)).to_json())
    assert "4111111111111111" not in text
    assert "SECRETNAME" not in text
    assert "TOTAL" not in text
    for _, words in sample.rows:
        for word in words:
            if len(word) >= 4 and not word.replace(",", "").isdigit():
                assert word not in text
    assert all(ch.isascii() for ch in text)


_ALLOWED_IMPORTS = ("PIL", "image_inspector.classify", "image_inspector.quality.metrics")
_TYPE_ONLY = ("image_inspector.ocr.result", "image_inspector.quality.result")
_STDLIB_OK = {
    "collections",
    "dataclasses",
    "math",
    "re",
    "statistics",
    "time",
    "typing",
    "__future__",
}


def test_classify_package_is_advisory_only() -> None:
    """classify/ cannot reach the bot, storage, workers, network, files, processes or
    models: it can neither store, send, download nor approve anything (PHASE_5.md §7)."""
    for path in sorted((ROOT / "image_inspector" / "classify").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                top = name.split(".")[0]
                assert (
                    top in _STDLIB_OK or name.startswith(_ALLOWED_IMPORTS) or name in _TYPE_ONLY
                ), (path.name, name)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("open", "eval", "exec", "print", "__import__")
            if isinstance(node, ast.Attribute):
                assert node.attr not in ("save", "write_bytes", "write_text", "urlopen")


def test_no_model_files_or_ml_dependencies() -> None:
    """Phase 5 ships the rules classifier only: no checkpoint, no ML runtime."""
    manifest = json.loads((ROOT / "models" / "MANIFEST.json").read_text(encoding="utf-8"))
    assert "clip" not in json.dumps(manifest).lower()
    assert "siglip" not in json.dumps(manifest).lower()
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    for package in ("onnxruntime", "torch", "numpy", "open-clip", "transformers", "opencv"):
        assert f'name = "{package}"' not in lock, package


# ------------------------------------------------------------------ runtime and memory


@pytest.mark.parametrize("label", ["document", "screenshot", "photo"])
def test_runtime_on_12_megapixels(label: str) -> None:
    sample = ci.GENERATORS[label](3)
    image = sample.image.resize((3000, 4000) if sample.image.height > sample.image.width
                                else (4000, 3000))  # fmt: skip
    classify(image)  # warm-up
    started = time.perf_counter()
    result = classify(image)
    elapsed = time.perf_counter() - started
    assert result.status == "ok"
    # Target 0.5 s on the sandbox (PHASE_5.md §5); the bound leaves room for slow CI.
    assert elapsed < 2.0, elapsed


_MEMORY_PROBE = """
import sys
sys.path.insert(0, {root!r})
from PIL import Image
from image_inspector.classify import classify
from tests.support import class_images as ci


def status(key):
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith(key):
                return int(line.split()[1]) // 1024
    raise SystemExit("no " + key)


image = ci.photo(1).image.resize((4000, 3000))
classify(image.resize((64, 64)))  # imports and caches
before = status("VmRSS")
try:
    with open("/proc/self/clear_refs", "w") as f:
        f.write("5")  # reset the peak (VmHWM) to the current RSS
except OSError:
    raise SystemExit("skip")
classify(image)
print(status("VmHWM") - before)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/self/status")
def test_memory_growth_on_12_megapixels_is_bounded() -> None:
    out = subprocess.run(  # noqa: S603 - our own interpreter and a fixed script
        [sys.executable, "-c", _MEMORY_PROBE.format(root=str(ROOT))],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if out.returncode and "skip" in out.stderr:
        pytest.skip("cannot reset the peak RSS (/proc/self/clear_refs not writable)")
    assert out.returncode == 0, out.stderr[-500:]
    growth_mib = int(out.stdout.strip())
    # The image itself (36 MiB) is resident; features work on <=1024/800 px copies.
    assert growth_mib < 120, growth_mib


# ------------------------------------------------------------------ real engine


@requires_ocr_engine
@pytest.mark.parametrize("label", ["document", "invoice_receipt", "screenshot", "chart_table"])
def test_real_engine_pipeline(label: str, tmp_path: Path) -> None:
    assert ENGINE is not None
    path = tmp_path / "in.bin"
    ci.GENERATORS[label](3001).image.save(path, "PNG")
    ocr_pipeline.load({"tesseract_lib": str(ENGINE.lib), "tessdata_dir": str(ENGINE.tessdata)})
    try:
        msg = ocr_pipeline.run(path, JOB, LIMITS)
    finally:
        ocr_pipeline._state.clear()
    assert isinstance(msg, protocol.Result)
    assert msg.ocr is not None
    assert msg.classification is not None
    assert msg.classification.status == "ok"
    assert msg.classification.label == label


def test_stub_jpeg_through_pipeline(enabled: FakeEngine, tmp_path: Path) -> None:
    path = tmp_path / "in.bin"
    path.write_bytes(images.make_jpeg_with_exif((80, 40), 6))
    msg = ocr_pipeline.run(path, JOB, LIMITS)
    assert isinstance(msg, protocol.Result)
    assert msg.classification is not None
    assert msg.classification.status == "ok"
