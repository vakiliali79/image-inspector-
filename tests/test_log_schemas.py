"""Field specs, event declarations and the application's declared schemas."""

import ast
import importlib
import math
from pathlib import Path

import pytest
from annotated_types import Ge, Le

import image_inspector
import image_inspector.cli
import image_inspector.config as config_module
import image_inspector.security.tempfiles
from image_inspector.config import Settings
from image_inspector.errors import ErrorCode
from image_inspector.log_fields import (
    ERROR_CODE_FIELD,
    EXCEPTION_TYPE_FIELD,
    INVALID,
    SOURCE_LOCATION_FIELD,
    USER_KEY_FIELD,
    VERSION_FIELD,
    WARNING_CATEGORY_FIELD,
    BoolField,
    EnumField,
    FieldSpec,
    FieldSpecError,
    FloatField,
    IntField,
)
from image_inspector.logging_setup import (
    EventDeclarationError,
    InvalidEventNameError,
    declare_event,
    event_schema,
)

PACKAGE_DIR = Path(image_inspector.__file__).resolve().parent


def _declared_events() -> set[str]:
    """Every event name passed to declare_event() anywhere in the package (AST scan)."""
    names: set[str] = set()
    for path in PACKAGE_DIR.rglob("*.py"):
        module = "image_inspector." + ".".join(path.relative_to(PACKAGE_DIR).with_suffix("").parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "declare_event"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                names.add(node.args[0].value)
                if not module.endswith("__main__"):
                    importlib.import_module(module.removesuffix(".__init__"))
    return names


APP_EVENTS = _declared_events()


# ------------------------------------------------------------ field specs


def test_int_field() -> None:
    spec = IntField(0, 10)
    assert spec.validate(0) == 0
    assert spec.validate(10) == 10
    for bad in (-1, 11, True, False, 1.0, "1", None, [1]):
        assert spec.validate(bad) is INVALID


def test_float_field() -> None:
    spec = FloatField(0.0, 1.0)
    assert spec.validate(0.5) == 0.5
    assert spec.validate(1) == 1
    for bad in (1.01, -0.01, math.nan, math.inf, -math.inf, True, "0.5", None):
        assert spec.validate(bad) is INVALID


def test_bool_field() -> None:
    spec = BoolField()
    assert spec.validate(True) is True
    assert spec.validate(False) is False
    for bad in (0, 1, "true", None):
        assert spec.validate(bad) is INVALID


def test_enum_field() -> None:
    spec = EnumField({"ok", "failed"})
    assert spec.validate("ok") == "ok"
    for bad in ("OK", "ok ", "", "partial", 1, None, b"ok"):
        assert spec.validate(bad) is INVALID


class _StrSub(str):
    __slots__ = ()


def test_string_subclasses_are_rejected() -> None:
    assert EnumField({"ok"}).validate(_StrSub("ok")) is INVALID
    assert USER_KEY_FIELD.validate(_StrSub("a" * 64)) is INVALID


@pytest.mark.parametrize(
    ("spec", "good", "bad"),
    [
        (VERSION_FIELD, ["0.1.0", "12.0.3"], ["0.1", "v0.1.0", "0.1.0-rc1", "0.1.0\n", "1.2.3.4"]),
        (USER_KEY_FIELD, ["ab" * 32], ["AB" * 32, "ab" * 31, "ab" * 33, "5512345678", "g" * 64]),
        (
            SOURCE_LOCATION_FIELD,
            ["config.py:12", "__init__.py:1"],
            ["passport.jpg:1", "a/b.py:1", "x.py", "Private.py:1", "x.py:1234567"],
        ),
        (ERROR_CODE_FIELD, [c.value for c in ErrorCode], ["E_UNKNOWN", "temp_storage"]),
        (
            EXCEPTION_TYPE_FIELD,
            ["ValueError", "PermissionError", "TempStorageError", "KeyboardInterrupt"],
            ["MyPrivateError", "valueerror", "passport_scan"],
        ),
        (WARNING_CATEGORY_FIELD, ["UserWarning", "DeprecationWarning"], ["ValueError", "X"]),
    ],
)
def test_fixed_specs(spec: FieldSpec, good: list[object], bad: list[object]) -> None:
    for value in good:
        assert spec.validate(value) == value
    for value in bad:
        assert spec.validate(value) is INVALID


@pytest.mark.parametrize(
    "factory",
    [
        lambda: IntField(10, 0),
        lambda: IntField(0.0, 1),  # type: ignore[arg-type]
        lambda: FloatField(1.0, 0.0),
        lambda: FloatField(0.0, math.inf),
        lambda: EnumField(set()),
        lambda: EnumField({"has space"}),
        lambda: EnumField({"1starts_with_digit"}),
        lambda: EnumField({"x" * 65}),
    ],
)
def test_invalid_specs_are_rejected(factory: object) -> None:
    with pytest.raises(FieldSpecError):
        factory()  # type: ignore[operator]


# ------------------------------------------------------------ declarations


@pytest.mark.parametrize(
    "field",
    ["text", "result", "caption", "filename", "telegram_id", "user_id", "chat_id", "api_key"],
)
def test_sensitive_field_names_cannot_be_declared(field: str) -> None:
    with pytest.raises(EventDeclarationError, match="sensitive"):
        declare_event("test.decl_sensitive", **{field: IntField(0, 1)})
    assert event_schema("test.decl_sensitive") is None


def test_user_key_requires_user_key_field() -> None:
    with pytest.raises(EventDeclarationError, match="USER_KEY_FIELD"):
        declare_event("test.decl_user_key", user_key=EnumField({"x"}))
    declare_event("test.decl_user_key_ok", user_key=USER_KEY_FIELD)


@pytest.mark.parametrize("field", ["Count", "1x", "_x", "x" * 65])
def test_malformed_field_names_cannot_be_declared(field: str) -> None:
    with pytest.raises(EventDeclarationError, match="field names"):
        declare_event("test.decl_name", **{field: IntField(0, 1)})


def test_field_spec_must_be_a_spec() -> None:
    with pytest.raises(EventDeclarationError, match="FieldSpec"):
        declare_event("test.decl_type", count=int)  # type: ignore[arg-type]


def test_malformed_event_name_cannot_be_declared() -> None:
    with pytest.raises(InvalidEventNameError):
        declare_event("Not Valid")


def test_redeclaration_must_match() -> None:
    declare_event("test.decl_again", n=IntField(0, 5))
    declare_event("test.decl_again", n=IntField(0, 5))  # identical: fine
    with pytest.raises(EventDeclarationError, match="different schema"):
        declare_event("test.decl_again", n=IntField(0, 6))
    schema = event_schema("test.decl_again")
    assert schema is not None
    assert dict(schema) == {"n": IntField(0, 5)}
    with pytest.raises(TypeError):
        schema["m"] = IntField(0, 1)  # type: ignore[index]


# ------------------------------------------------------------ application schemas


def test_application_events_are_declared() -> None:
    for event in APP_EVENTS:
        assert event_schema(event) is not None, event


def test_no_application_field_is_free_text() -> None:
    allowed = (IntField, FloatField, BoolField, EnumField)
    fixed = (VERSION_FIELD, USER_KEY_FIELD, SOURCE_LOCATION_FIELD)
    for event in APP_EVENTS:
        schema = event_schema(event)
        assert schema is not None
        for spec in schema.values():
            assert isinstance(spec, allowed) or spec in fixed


def test_startup_schema_mirrors_settings_constraints() -> None:
    schema = event_schema("startup")
    assert schema is not None
    settings_fields = Settings.model_fields
    public = {
        "app_env",
        "log_level",
        "log_format",
        "job_timeout_seconds",
        "worker_count",
        "queue_max_size",
        "max_file_size_mb",
        "max_image_pixels",
        "stale_dir_max_age_seconds",
        "min_image_side",
        "rate_limit_per_minute",
        "worker_max_jobs",
        "worker_rss_limit_mb",
        "deepseek_timeout_seconds",
        "vision_max_side",
        "storage_enabled",
        "user_storage_quota_bytes",
    }
    derived = {
        "allowed_user_count", "admin_user_count", "access_mode",
        "deepseek_api_key_configured", "deepseek_model_default", "deepseek_base_url_default",
    }  # fmt: skip
    assert set(schema) == public | derived | {"version"}
    assert set(Settings.model_construct().public_summary()) == public | derived
    for count in ("allowed_user_count", "admin_user_count"):
        count_spec = schema[count]
        assert isinstance(count_spec, IntField)
        assert (count_spec.min_value, count_spec.max_value) == (0, config_module._MAX_USER_LIST)
    assert schema["access_mode"] == EnumField({"allow_list", "public"})
    flags = ("deepseek_api_key_configured", "deepseek_model_default", "deepseek_base_url_default")
    for flag in flags:
        assert isinstance(schema[flag], BoolField)
    for name in public:
        spec = schema[name]
        info = settings_fields[name]
        if isinstance(spec, IntField):
            ge = next(m.ge for m in info.metadata if isinstance(m, Ge))
            le = next(m.le for m in info.metadata if isinstance(m, Le))
            assert (spec.min_value, spec.max_value) == (ge, le), name
        elif isinstance(spec, BoolField):
            assert info.annotation is bool, name
        else:
            assert isinstance(spec, EnumField)
            assert spec.values == frozenset(info.annotation.__args__), name  # type: ignore[union-attr]
    assert image_inspector.cli is not None


def test_event_scan_finds_all_layers() -> None:
    assert {
        "startup", "self_check_passed", "temp_sweep_done", "worker_recovery_sweep",
        "job_finished", "worker_stuck", "update_failed", "image_rejected", "db_pruned",
    } <= APP_EVENTS  # fmt: skip
