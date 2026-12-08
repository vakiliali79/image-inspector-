"""Phase 3 pipeline: decode and sanitise (as the stub), then Persian/English OCR.

``load(options)`` runs in the worker before ``READY`` (worker_main step 6): it loads
the Tesseract library and the models once per worker, so a missing library or model
file fails the worker start, not a user's job. ``run`` returns the image metadata plus
the :class:`~image_inspector.ocr.result.OcrResult`.

Options are JSON primitives built by the bot from settings
(:func:`image_inspector.bot.app.supervisor_config`). Nothing here logs: the worker
has no log handler for content, and errors are reported as fixed codes.
"""

from pathlib import Path
from typing import Final

from image_inspector.errors import ErrorCode
from image_inspector.ocr.engine import OcrConfig, TesseractOcr
from image_inspector.ocr.layout import Tiers
from image_inspector.ocr.normalize import NormalizationConfig
from image_inspector.pipeline.stub import decode
from image_inspector.workers.protocol import Error, Result, WorkerMessage

_state: dict[str, TesseractOcr] = {}
_ENGINE: Final[str] = "engine"


_PATH_KEYS: Final[tuple[str, ...]] = ("tesseract_lib", "tessdata_dir")
_ENGINE_KEYS: Final[dict[str, type]] = {
    "max_side": int,
    "target_line_height": int,
    "orientation": bool,
    "combine": bool,
    "check_missed_text": bool,
}
_NORM_KEYS: Final[tuple[str, ...]] = ("n2_separators", "n3_percent", "n4_yeh_kaf", "n5_strip_marks")
_TIER_KEYS: Final[dict[str, str]] = {"tier_confident": "confident", "tier_unreadable": "unreadable"}


def config_from_options(options: dict[str, object]) -> OcrConfig:
    """Build the engine configuration; unknown keys or wrong types raise ``ValueError``."""
    engine: dict[str, object] = {}
    norm: dict[str, bool] = {}
    tiers: dict[str, float] = {}
    paths: dict[str, Path] = {}
    for key, value in options.items():
        if key in _PATH_KEYS and type(value) is str:
            paths[key] = Path(value)
        elif key in _ENGINE_KEYS and type(value) is _ENGINE_KEYS[key]:
            engine[key] = value
        elif key in _NORM_KEYS and type(value) is bool:
            norm[key] = value
        elif key in _TIER_KEYS and type(value) is float:
            tiers[_TIER_KEYS[key]] = value
        else:
            raise ValueError("invalid OCR option")
    if set(paths) != set(_PATH_KEYS):
        raise ValueError("missing OCR option")
    return OcrConfig(
        tesseract_lib=paths["tesseract_lib"],
        tessdata_dir=paths["tessdata_dir"],
        tiers=Tiers(**tiers),
        normalization=NormalizationConfig(**norm),
        **engine,  # type: ignore[arg-type]
    )


def load(options: dict[str, object]) -> None:
    _state[_ENGINE] = TesseractOcr(config_from_options(options))


def run(input_path: Path, job_id: str, limits: dict[str, int]) -> WorkerMessage:
    engine = _state.get(_ENGINE)
    if engine is None:
        return Error(job_id, ErrorCode.INTERNAL)
    decoded = decode(input_path, job_id, limits)
    if isinstance(decoded, Error):
        return decoded
    image, metadata = decoded
    try:
        ocr = engine.recognise(image.image)
    except Exception:
        return Error(job_id, ErrorCode.OCR_FAILED)
    finally:
        image.image.close()
    return Result(job_id, metadata, ocr)
