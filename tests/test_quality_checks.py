"""Phase 4 quality checks on synthetic, deterministic images (tests/support/quality_images.py).

Synthetic results only: each test shows that a check responds to the defect it targets,
at a known strength, and stays quiet on clean input. Real-photo accuracy is not measured
here (PHASE_4.md §6).
"""

import functools

import pytest
from PIL import Image

from image_inspector.quality import analyse
from image_inspector.quality.jpeg import JpegQuality
from image_inspector.quality.result import CHECKS, QualityResult
from tests.support import quality_images as qi


@functools.cache
def _doc(**kwargs: object) -> qi.Doc:
    return qi.document(**kwargs)  # type: ignore[arg-type]


def _base() -> qi.Doc:
    return _doc()


def _flat() -> qi.Doc:
    return _doc(table=None)


def _ocr(image: Image.Image, doc: qi.Doc, **kwargs: object) -> object:
    return qi.ocr_for(image.size, doc.line_boxes, **kwargs)  # type: ignore[arg-type]


def run(image: Image.Image, *, with_ocr: qi.Doc | None = None, **kwargs: object) -> QualityResult:
    ocr = _ocr(image, with_ocr, **kwargs) if with_ocr is not None else None
    result = analyse(image, ocr)  # type: ignore[arg-type]
    # Every result is complete and survives the strict worker -> bot round trip.
    assert [c.check for c in result.checks] == list(CHECKS)
    assert QualityResult.from_json(result.to_json()) == result
    return result


def types(result: QualityResult) -> set[str]:
    return {i.type for i in result.issues}


# ------------------------------------------------------------------ clean input


@pytest.mark.parametrize("name", ["table", "flat", "small_font_ok", "coloured_paper"])
def test_clean_documents_have_no_issues(name: str) -> None:
    doc = {
        "table": _base(),
        "flat": _flat(),
        "small_font_ok": _doc(text_size=22),
        "coloured_paper": _doc(page=215, table=60),
    }[name]
    result = run(doc.image, with_ocr=doc)
    assert result.status == "ok"
    assert result.issues == ()
    assert result.outcome("blur").outcome == "ok"  # type: ignore[union-attr]


def test_clean_document_without_ocr_has_no_issues() -> None:
    assert run(_base().image).issues == ()


# ------------------------------------------------------------------ blur


@pytest.mark.parametrize("radius", [0.0, 1.0])
def test_sharp_or_slightly_soft_is_not_blur(radius: float) -> None:
    image = qi.blur(_base().image, radius) if radius else _base().image
    assert "blur" not in types(run(image, with_ocr=_base()))


@pytest.mark.parametrize(("radius", "minimum"), [(2.5, "low"), (4.0, "high"), (8.0, "critical")])
def test_blur_is_detected_with_growing_severity(radius: float, minimum: str) -> None:
    order = ("low", "medium", "high", "critical")
    issue = run(qi.blur(_base().image, radius), with_ocr=_base()).issue("blur")
    assert issue is not None
    assert issue.status == "detected"
    assert order.index(issue.severity) >= order.index(minimum)
    assert issue.explanation == "blur_text"  # measured on the OCR text region


def test_blur_measured_on_text_not_on_page_size() -> None:
    """A large, sharp photo whose small text is blurred is still reported (text region)."""
    doc = _doc(size=(2400, 3200), text_size=56)
    image = qi.blur(doc.image, 5)
    issue = run(image, with_ocr=doc).issue("blur")
    assert issue is not None
    assert issue.status == "detected"


# ------------------------------------------------------------------ exposure, contrast


@pytest.mark.parametrize(("gain", "severity"), [(0.35, "medium"), (0.15, "critical")])
def test_underexposure(gain: float, severity: str) -> None:
    issue = run(qi.exposure(_base().image, gain)).issue("underexposed")
    assert issue is not None
    assert issue.status == "detected"
    assert issue.severity == severity


@pytest.mark.parametrize(("offset", "severity"), [(110, "low"), (180, "high")])
def test_overexposure(offset: int, severity: str) -> None:
    issue = run(qi.exposure(_base().image, 1.0, offset)).issue("overexposed")
    assert issue is not None
    assert issue.status == "detected"
    assert issue.severity == severity


def test_white_page_with_dark_text_is_not_overexposed() -> None:
    result = run(_flat().image, with_ocr=_flat())
    assert not {"overexposed", "underexposed", "low_contrast"} & types(result)


def test_pale_unclipped_image_is_low_contrast_not_overexposed() -> None:
    result = run(qi.contrast(_base().image, 0.15, 170))
    assert types(result) == {"low_contrast"}
    assert result.issue("low_contrast").severity == "high"  # type: ignore[union-attr]


@pytest.mark.parametrize(("factor", "severity"), [(0.35, "medium"), (0.15, "high")])
def test_low_contrast(factor: float, severity: str) -> None:
    issue = run(qi.contrast(_base().image, factor, 170)).issue("low_contrast")
    assert issue is not None
    assert issue.severity == severity


def test_high_contrast_is_ok() -> None:
    result = run(qi.contrast(_base().image, 1.4, 128))
    assert "low_contrast" not in types(result)


def test_dark_image_is_not_also_reported_as_low_contrast() -> None:
    result = run(qi.exposure(_base().image, 0.15))
    assert "low_contrast" not in types(result)
    check = result.outcome("contrast")
    assert check is not None
    assert check.metrics.get("explained_by_exposure") == 1.0


# ------------------------------------------------------------------ resolution


@pytest.mark.parametrize(
    ("short", "severity"),
    [(1200, None), (600, "low"), (400, "medium"), (250, "high"), (150, "critical")],
)
def test_resolution_bands(short: int, severity: str | None) -> None:
    issue = run(qi.downscale(_base().image, short)).issue("low_resolution")
    if severity is None:
        assert issue is None
    else:
        assert issue is not None
        assert issue.severity == severity
        assert issue.confidence == 1.0


def test_small_text_from_ocr_line_height() -> None:
    doc = _doc(text_size=11)
    issue = run(doc.image, with_ocr=doc).issue("small_text")
    assert issue is not None
    assert issue.status == "detected"
    assert issue.metrics["text_line_height"] < 12


# ------------------------------------------------------------------ rotation


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_rotation_reported_from_osd(degrees: int) -> None:
    image = qi.rotate_quarter(_base().image, degrees)
    rows = [(0, 0, 10, 10)]  # the boxes do not matter for this check
    ocr = qi.ocr_for(image.size, rows, orientation=degrees)
    result = analyse(image, ocr)
    issue = result.issue("rotated")
    assert issue is not None
    assert (issue.status, issue.severity, issue.explanation) == (
        "detected",
        "low",
        f"rotated_{degrees}",
    )


def test_upright_is_not_rotated() -> None:
    result = run(_base().image, with_ocr=_base())
    assert result.outcome("rotation").outcome == "ok"  # type: ignore[union-attr]


@pytest.mark.parametrize(("source", "confidence"), [("osd_rotated", 0.95), ("osd", 0.40)])
def test_uncertain_rotation_is_only_possible(source: str, confidence: float) -> None:
    image = qi.rotate_quarter(_base().image, 90)
    ocr = qi.ocr_for(image.size, [(10, 10, 200, 40)], orientation=90, source=source,
                     confidence=confidence)  # fmt: skip
    issue = analyse(image, ocr).issue("rotated")
    assert issue is not None
    assert issue.status == "possible"


def test_rotation_not_applicable_without_ocr_or_when_unknown() -> None:
    assert run(_base().image).outcome("rotation").reason == "no_ocr"  # type: ignore[union-attr]
    ocr = qi.ocr_for(_base().image.size, _base().line_boxes, source="none")
    result = analyse(_base().image, ocr)
    assert result.outcome("rotation").reason == "orientation_unknown"  # type: ignore[union-attr]


# ------------------------------------------------------------------ skew


@pytest.mark.parametrize("angle", [0.0, 0.8, -1.0])
def test_no_or_negligible_skew(angle: float) -> None:
    image = qi.skew(_base().image, angle) if angle else _base().image
    assert "skewed" not in types(run(image))


@pytest.mark.parametrize(
    ("angle", "severity"), [(2.0, "low"), (-4.0, "medium"), (10.0, "high"), (-16.0, "critical")]
)
def test_skew_angle_sign_and_severity(angle: float, severity: str) -> None:
    issue = run(qi.skew(_base().image, angle)).issue("skewed")
    assert issue is not None
    assert issue.severity == severity
    assert issue.metrics["angle"] == pytest.approx(angle, abs=1.0)


def test_skew_not_applicable_on_non_document() -> None:
    result = run(qi.photo())
    assert "skewed" not in types(result)


# ------------------------------------------------------------------ glare


def test_glare_on_page_is_detected_with_region() -> None:
    doc = _doc(page=205)
    image = qi.glare(doc.image, (0.5, 0.3), 0.12)
    issue = run(image, with_ocr=doc).issue("glare")
    assert issue is not None
    assert issue.status == "detected"
    assert issue.explanation == "glare_text"  # it covers recognised text
    w, h = image.size
    (x0, y0, x1, y1), *_ = issue.regions
    assert x0 < 0.5 * w < x1
    assert y0 < 0.3 * h < y1


def test_glare_size_drives_severity() -> None:
    doc = _doc(page=205)
    small = run(qi.glare(doc.image, (0.5, 0.5), 0.05)).issue("glare")
    large = run(qi.glare(doc.image, (0.5, 0.5), 0.25)).issue("glare")
    assert small is not None
    assert large is not None
    order = ("low", "medium", "high", "critical")
    assert order.index(large.severity) > order.index(small.severity)


def test_glare_on_near_white_page_is_only_possible() -> None:
    issue = run(qi.glare(_base().image, (0.5, 0.4))).issue("glare")
    assert issue is not None
    assert issue.status == "possible"


def test_white_page_without_glare_is_not_glare() -> None:
    for doc in (_base(), _flat(), _doc(page=205)):
        assert "glare" not in types(run(doc.image, with_ocr=doc))


def test_glare_not_judged_on_very_white_scan() -> None:
    doc = _doc(page=250, table=None)
    result = run(doc.image, with_ocr=doc)
    assert result.outcome("glare").reason == "white_background"  # type: ignore[union-attr]


# ------------------------------------------------------------------ cropping


@pytest.mark.parametrize("side", ["right", "left", "bottom"])
def test_text_cut_at_edge_detected(side: str) -> None:
    doc = _flat()
    fraction = 0.15
    if side == "bottom":  # cut through the middle of a text row
        _, y0, _, y1 = doc.line_boxes[len(doc.line_boxes) * 3 // 4]
        fraction = 1 - (y0 + y1) / 2 / doc.image.height
    image = qi.crop_side(doc.image, side, fraction)
    ocr = qi.ocr_for(image.size, qi.crop_rows(doc.line_boxes, doc.image.size, side, fraction))
    issue = analyse(image, ocr).issue("text_cut_at_edge")
    assert issue is not None
    assert issue.status == "detected"
    w, h = image.size
    edge = {"right": (2, w), "left": (0, 0), "bottom": (3, h)}[side]
    assert any(abs(r[edge[0]] - edge[1]) <= 8 for r in issue.regions)


def test_document_edge_cut_detected_with_text() -> None:
    doc = _base()
    image = qi.crop_side(doc.image, "bottom", 0.2)
    ocr = qi.ocr_for(image.size, qi.crop_rows(doc.line_boxes, doc.image.size, "bottom", 0.2))
    issue = analyse(image, ocr).issue("document_edge_cut")
    assert issue is not None
    assert issue.status == "detected"


def test_document_edge_cut_without_text_evidence_is_possible() -> None:
    issue = run(qi.crop_side(_base().image, "bottom", 0.12)).issue("document_edge_cut")
    assert issue is not None
    assert issue.status == "possible"


def test_full_document_in_frame_is_not_cropped() -> None:
    for doc in (_base(), _flat()):
        result = run(doc.image, with_ocr=doc)
        assert not {"text_cut_at_edge", "document_edge_cut"} & types(result)
        assert result.outcome("cropping").outcome == "ok"  # type: ignore[union-attr]


def test_text_near_but_not_at_edge_is_not_cut() -> None:
    doc = _flat()
    image = qi.crop_side(doc.image, "right", 0.05)  # into the margin only
    rows = qi.crop_rows(doc.line_boxes, doc.image.size, "right", 0.05)
    assert "text_cut_at_edge" not in types(analyse(image, qi.ocr_for(image.size, rows)))


def test_edge_word_without_ink_at_edge_is_only_possible() -> None:
    """OCR box at the edge but no ink touching it: a weak indication only."""
    doc = _flat()
    w = doc.image.width
    ocr = qi.ocr_for(doc.image.size, [(w - 300, 100, w, 140)], words_per_row=1)
    issue = analyse(doc.image, ocr).issue("text_cut_at_edge")
    assert issue is not None
    assert issue.status == "possible"


# ------------------------------------------------------------------ JPEG


@pytest.mark.parametrize(
    ("quality", "exact", "expected"),
    [(90, True, None), (60, True, ("low", "detected")), (20, True, ("high", "detected")),
     (10, False, ("critical", "possible"))],
)  # fmt: skip
def test_jpeg_quality_bands(quality: int, exact: bool, expected: tuple[str, str] | None) -> None:
    result = analyse(_base().image, None, JpegQuality(quality, exact))
    issue = result.issue("jpeg_low_quality")
    if expected is None:
        assert issue is None
        assert result.outcome("jpeg").outcome == "ok"  # type: ignore[union-attr]
    else:
        assert issue is not None
        assert (issue.severity, issue.status) == expected


def test_jpeg_not_applicable_for_other_formats() -> None:
    assert run(_base().image).outcome("jpeg").reason == "not_jpeg"  # type: ignore[union-attr]


# ------------------------------------------------------------------ blank, non-document, mixed


@pytest.mark.parametrize("level", [230, 128])
def test_blank_image(level: int) -> None:
    result = run(qi.blank(level=level))
    assert types(result) == {"blank_image"}
    issue = result.issue("blank_image")
    assert issue is not None
    assert (issue.status, issue.severity) == ("detected", "critical")
    for check in ("blur", "contrast", "skew", "glare", "cropping"):
        assert result.outcome(check).reason == "blank"  # type: ignore[union-attr]


def test_black_frame_is_blank_and_underexposed() -> None:
    assert types(run(qi.blank(level=12))) == {"blank_image", "underexposed"}


def test_non_document_photo_raises_nothing_document_specific() -> None:
    result = run(qi.photo())
    assert not {"skewed", "glare", "text_cut_at_edge", "document_edge_cut", "blank_image"} & types(
        result
    )
    assert result.outcome("cropping").outcome == "not_applicable"  # type: ignore[union-attr]


def test_mixed_quality_reports_each_defect_once() -> None:
    doc = _doc(page=205)
    image = qi.exposure(qi.skew(qi.glare(doc.image, (0.3, 0.3)), 5), 0.5)
    image = qi.blur(image, 3)
    result = run(image)
    found = types(result)
    assert {"blur", "skewed"} <= found
    assert len(result.issues) == len(found)  # no duplicates
    severities = ("low", "medium", "high", "critical")
    ranks = [severities.index(i.severity) for i in result.issues]
    assert ranks == sorted(ranks, reverse=True)  # most severe first


# ------------------------------------------------------------------ odd inputs


@pytest.mark.parametrize(
    "image",
    [
        Image.new("RGB", (1, 1), "white"),
        Image.new("RGB", (3, 2), "black"),
        Image.new("RGB", (4000, 2), "gray"),
        Image.new("RGB", (2, 4000), "gray"),
        Image.new("L", (64, 64), 100),
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)),
        Image.new("P", (64, 64)),
    ],
)
def test_degenerate_images_never_raise(image: Image.Image) -> None:
    result = analyse(image)
    assert result.status == "ok"
    assert QualityResult.from_json(result.to_json()) == result


def test_does_not_modify_the_input_image() -> None:
    image = _base().image.copy()
    before = image.tobytes()
    analyse(image, _ocr(image, _base()))  # type: ignore[arg-type]
    assert image.tobytes() == before


def test_deterministic() -> None:
    image = qi.glare(qi.skew(_doc(page=205).image, 3), (0.4, 0.4))
    a, b = analyse(image), analyse(image)
    assert a.to_json() | {"duration_ms": 0} == b.to_json() | {"duration_ms": 0}


def test_ocr_boxes_outside_the_image_are_tolerated() -> None:
    image = qi.downscale(_base().image, 600)
    ocr = qi.ocr_for((5000, 5000), [(4000, 4000, 4900, 4040)])  # from a different frame
    result = analyse(image, ocr)
    assert result.status == "ok"
    assert "text_cut_at_edge" not in types(result)
    w, h = image.size
    partly = qi.ocr_for((5000, 5000), [(w - 200, 100, w + 300, 140)], words_per_row=1)
    issue = analyse(image, partly).issue("text_cut_at_edge")
    assert issue is not None
    assert all(x1 <= w and y1 <= h for _, _, x1, y1 in issue.regions)
