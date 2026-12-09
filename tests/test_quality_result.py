"""Quality result schema v1: round trip and strict validation (it crosses the worker ->
bot process boundary, so a compromised worker must not be able to smuggle content)."""

import contextlib
import copy
import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from image_inspector.quality.jpeg import JpegQuality, estimate, ijg_table
from image_inspector.quality.result import (
    CHECKS,
    EXPLANATIONS,
    ISSUE_TYPES,
    MAX_ISSUES,
    QualityCheck,
    QualityIssue,
    QualityResult,
    QualityResultError,
)
from image_inspector.quality.thresholds import severity_larger_worse, severity_smaller_worse


def sample() -> QualityResult:
    checks = tuple(
        QualityCheck(name, "ok", None, {"value": 1.5})
        if name not in ("blur", "jpeg")
        else (
            QualityCheck("blur", "issue", None, {"blur_whole": 0.7})
            if name == "blur"
            else QualityCheck("jpeg", "not_applicable", "not_jpeg", {})
        )
        for name in CHECKS
    )
    issue = QualityIssue(
        "blur", "detected", "medium", 0.82, "blur_text", "blur", ((0, 0, 10, 10),), {"x": 1.0}
    )
    return QualityResult(1, "ok", 100, 80, checks, (issue,), 12)


def as_json() -> dict[str, Any]:
    return json.loads(json.dumps(sample().to_json()))  # type: ignore[no-any-return]


def test_round_trip_through_json_text() -> None:
    assert QualityResult.from_json(as_json()) == sample()


def test_failed_result() -> None:
    failed = QualityResult.failed(10, 20, 5)
    assert failed.status == "failed"
    assert failed.checks == ()
    assert failed.issues == ()
    assert QualityResult.from_json(failed.to_json()) == failed
    bad = sample().to_json() | {"status": "failed"}
    with pytest.raises(QualityResultError):
        QualityResult.from_json(bad)


def test_helpers() -> None:
    result = sample()
    assert result.issue("blur") is not None
    assert result.issue("glare") is None
    assert result.outcome("jpeg").reason == "not_jpeg"  # type: ignore[union-attr]
    assert result.max_severity == "medium"
    assert QualityResult.failed(1, 1, 0).max_severity is None
    assert result.issues[0].check == "blur"


def test_every_issue_type_and_explanation_maps_to_a_check() -> None:
    assert set(ISSUE_TYPES.values()) <= set(CHECKS)
    assert set(EXPLANATIONS.values()) == set(ISSUE_TYPES)


def _mutate(path: list[object], value: object) -> dict[str, Any]:
    data = as_json()
    target: Any = data
    for key in path[:-1]:
        target = target[key]
    if value is _DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return data


_DELETE = object()


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (["schema_version"], 2),
        (["schema_version"], True),
        (["status"], "maybe"),
        (["image_width"], 0),
        (["image_height"], 2_000_000),
        (["duration_ms"], -1),
        (["extra"], 1),
        (["checks", 0, "check"], "colour"),
        (["checks", 0, "outcome"], "fine"),
        (["checks", 0, "reason"], "blank"),  # reason without not_applicable
        (["checks", 9, "reason"], "because"),
        (["checks", 9, "reason"], None),
        (["checks", 0, "metrics"], {"Bad Key": 1.0}),
        (["checks", 0, "metrics"], {"k": float("nan")}),
        (["checks", 0, "metrics"], {"k": 1e12}),
        (["checks", 0, "metrics"], {"k": "text"}),
        (["checks", 0, "metrics"], {f"k{i}": 1.0 for i in range(17)}),
        (["issues", 0, "type"], "smudge"),
        (["issues", 0, "status"], "certain"),
        (["issues", 0, "severity"], "extreme"),
        (["issues", 0, "confidence"], 1.5),
        (["issues", 0, "confidence"], True),
        (["issues", 0, "explanation"], "glare"),  # belongs to another issue type
        (["issues", 0, "explanation"], "free text"),
        (["issues", 0, "suggestion"], "glare"),
        (["issues", 0, "regions"], [[0, 0, 0, 10]]),  # empty box
        (["issues", 0, "regions"], [[0, 0, 101, 10]]),  # outside the image
        (["issues", 0, "regions"], [[0, 0, 10]]),
        (["issues", 0, "regions"], [[0, 0, 10, 10.5]]),
        (["issues", 0, "regions"], [[0, 0, 1, 1]] * 17),
        (["issues", 0, "metrics"], []),
        (["issues", 0, "extra"], 1),
        (["checks", 1, "outcome"], "ok"),  # the issue's check does not report it
    ],
)
def test_invalid_structures_are_rejected(path: list[object], value: object) -> None:
    with pytest.raises(QualityResultError) as excinfo:
        QualityResult.from_json(_mutate(path, value))
    assert str(excinfo.value) in ("invalid quality result", "unsupported schema version")


def test_check_order_and_duplicates_are_rejected() -> None:
    data = as_json()
    data["checks"] = list(reversed(data["checks"]))
    with pytest.raises(QualityResultError):
        QualityResult.from_json(data)
    data = as_json()
    data["checks"].append(copy.deepcopy(data["checks"][0]))
    with pytest.raises(QualityResultError):
        QualityResult.from_json(data)


def test_issue_without_its_check_is_rejected() -> None:
    data = as_json()
    data["checks"] = [c for c in data["checks"] if c["check"] != "blur"]
    with pytest.raises(QualityResultError):
        QualityResult.from_json(data)


def test_too_many_issues_rejected() -> None:
    data = as_json()
    data["issues"] = data["issues"] * (MAX_ISSUES + 1)
    with pytest.raises(QualityResultError):
        QualityResult.from_json(data)


@settings(max_examples=200, deadline=None)
@given(
    st.recursive(
        st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8),
        lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner),
        max_leaves=20,
    )
)
def test_arbitrary_json_never_crashes(data: object) -> None:
    with contextlib.suppress(QualityResultError):
        QualityResult.from_json(data)


# ------------------------------------------------------------------ JPEG estimate


@pytest.mark.parametrize("quality", [1, 10, 25, 49, 50, 51, 75, 90, 100])
def test_jpeg_estimate_exact_for_ijg_tables(quality: int) -> None:
    assert estimate({0: list(ijg_table(quality))}) == JpegQuality(quality, True)


def test_jpeg_estimate_for_a_custom_table_is_approximate() -> None:
    table = [min(255, v + 3) for v in ijg_table(70)]
    found = estimate({0: table})
    assert found is not None
    assert not found.exact
    assert 55 <= found.quality <= 75


@pytest.mark.parametrize("tables", [{}, {1: [1] * 64}, {0: [1] * 63}, {0: [0] * 64}])
def test_jpeg_estimate_rejects_odd_tables(tables: dict[int, list[int]]) -> None:
    assert estimate(tables) is None


@pytest.mark.parametrize("quality", [95, 70, 40, 12])
def test_jpeg_estimate_from_pillow_files(quality: int) -> None:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(buffer, "JPEG", quality=quality)
    with Image.open(buffer) as opened:
        assert estimate(opened.quantization) == JpegQuality(quality, True)  # type: ignore[attr-defined]


# ------------------------------------------------------------------ severity helpers


def test_severity_helpers_boundaries() -> None:
    bounds = (1.0, 2.0, 3.0, 4.0)
    assert severity_larger_worse(0.99, bounds) is None
    assert severity_larger_worse(1.0, bounds) == "low"
    assert severity_larger_worse(4.0, bounds) == "critical"
    down = (40.0, 30.0, 20.0, 10.0)
    assert severity_smaller_worse(40.0, down) is None
    assert severity_smaller_worse(39.9, down) == "low"
    assert severity_smaller_worse(9.0, down) == "critical"
