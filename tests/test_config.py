import tempfile
from pathlib import Path

import pytest

from image_inspector.config import Settings, load_settings
from image_inspector.errors import ConfigError, ErrorCode
from tests.conftest import FAKE_BOT_TOKEN, FAKE_PSEUDONYM_KEY


def _problems(exc: pytest.ExceptionInfo[ConfigError]) -> str:
    return "\n".join(exc.value.problems)


def test_defaults_with_minimal_valid_env(valid_env: Path) -> None:
    s = load_settings()
    assert s.app_env == "development"
    assert s.log_level == "INFO"
    assert s.log_format == "json"
    assert s.job_timeout_seconds == 60
    assert s.worker_count == 1
    assert s.queue_max_size == 10
    assert s.max_file_size_mb == 20
    assert s.max_image_pixels == 40_000_000
    assert s.stale_dir_max_age_seconds == 600
    assert s.temp_root == valid_env
    assert s.bot_token.get_secret_value() == FAKE_BOT_TOKEN
    assert s.pseudonym_key.get_secret_value() == FAKE_PSEUDONYM_KEY


def test_default_temp_root_in_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_BOT_TOKEN)
    monkeypatch.setenv("PSEUDONYM_KEY", FAKE_PSEUDONYM_KEY)
    s = load_settings()
    assert s.temp_root == Path(tempfile.gettempdir()) / "image-inspector"


def test_settings_are_immutable(valid_env: Path) -> None:
    s = load_settings()
    with pytest.raises(Exception, match="frozen"):
        s.worker_count = 5  # type: ignore[misc]


def test_env_names_are_case_insensitive(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("worker_count", "3")
    monkeypatch.setenv("LOG_LEVEL", "warning")
    s = load_settings()
    assert s.worker_count == 3
    assert s.log_level == "WARNING"


def test_missing_both_secrets_lists_both() -> None:
    with pytest.raises(ConfigError) as info:
        load_settings()
    text = _problems(info)
    assert "BOT_TOKEN: Field required" in text
    assert "PSEUDONYM_KEY: Field required" in text
    assert info.value.code is ErrorCode.CONFIG_INVALID


def test_missing_pseudonym_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_BOT_TOKEN)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert _problems(info) == "PSEUDONYM_KEY: Field required"


@pytest.mark.parametrize(
    "token",
    [
        "bad",
        "123456789:short",
        "notdigits:AAFakeTokenForTestsOnly_abcdefghijk",
        "123456789:AAFake Token With Spaces_abcdefghij",
        "",
    ],
)
def test_invalid_bot_token_format(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("BOT_TOKEN", token)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "BOT_TOKEN" in _problems(info)


def test_placeholder_values_are_rejected(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "REPLACE_WITH_TOKEN_FROM_BOTFATHER")
    monkeypatch.setenv("PSEUDONYM_KEY", "REPLACE_WITH_64_HEX_CHARS_FROM_secrets.token_hex(32)")
    with pytest.raises(ConfigError) as info:
        load_settings()
    text = _problems(info)
    assert "BOT_TOKEN is still the placeholder" in text
    assert "PSEUDONYM_KEY is still the placeholder" in text


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("tooshort", "at least 32 bytes"),
        ("a" * 40, "too little variety"),
        ("abababababababababababababababababab", "too little variety"),
    ],
)
def test_weak_pseudonym_key(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, key: str, message: str
) -> None:
    monkeypatch.setenv("PSEUDONYM_KEY", key)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert message in _problems(info)


def test_secret_values_never_appear_in_errors(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_token = "123456789:THIS-IS-A-SECRET-VALUE but invalid!!"
    bad_key = "SECRETKEYVALUE-short"
    monkeypatch.setenv("BOT_TOKEN", bad_token)
    monkeypatch.setenv("PSEUDONYM_KEY", bad_key)
    monkeypatch.setenv("WORKER_COUNT", "not-a-number-SECRETISH")
    with pytest.raises(ConfigError) as info:
        load_settings()
    rendered = "\n".join([str(info.value), repr(info.value), *info.value.problems])
    assert bad_token not in rendered
    assert bad_key not in rendered
    assert "SECRETISH" not in rendered
    assert info.value.__cause__ is None  # pydantic error (with inputs) is not chained


def test_equal_secrets_rejected(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PSEUDONYM_KEY", FAKE_BOT_TOKEN)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "must differ from BOT_TOKEN" in _problems(info)


def test_settings_repr_hides_secrets(valid_env: Path) -> None:
    s = load_settings()
    text = repr(s) + str(s) + s.model_dump_json()
    assert FAKE_BOT_TOKEN not in text
    assert FAKE_PSEUDONYM_KEY not in text
    assert "BOT_TOKEN" not in str(s.public_summary()).upper()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JOB_TIMEOUT_SECONDS", "4"),
        ("JOB_TIMEOUT_SECONDS", "601"),
        ("WORKER_COUNT", "0"),
        ("WORKER_COUNT", "33"),
        ("QUEUE_MAX_SIZE", "0"),
        ("MAX_FILE_SIZE_MB", "21"),
        ("MAX_FILE_SIZE_MB", "0"),
        ("MAX_IMAGE_PIXELS", "999999"),
        ("STALE_DIR_MAX_AGE_SECONDS", "59"),
        ("WORKER_COUNT", "two"),
        ("APP_ENV", "staging"),
        ("LOG_LEVEL", "VERBOSE"),
        ("LOG_FORMAT", "xml"),
    ],
)
def test_out_of_range_and_invalid_values(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert name in _problems(info)


@pytest.mark.parametrize(
    "root", ["relative/dir", "/", "/tmp", "/etc", "/var", "/app", "/srv/../etc/x"]
)
def test_invalid_temp_root(valid_env: Path, monkeypatch: pytest.MonkeyPatch, root: str) -> None:
    monkeypatch.setenv("TEMP_ROOT", root)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "TEMP_ROOT" in _problems(info)


def test_temp_root_is_normalized(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEMP_ROOT", "/srv/image-inspector//tmp/")
    assert load_settings().temp_root == Path("/srv/image-inspector/tmp")


def test_stale_age_must_exceed_twice_job_timeout(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JOB_TIMEOUT_SECONDS", "400")
    monkeypatch.setenv("STALE_DIR_MAX_AGE_SECONDS", "700")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "at least 2 x JOB_TIMEOUT_SECONDS" in _problems(info)
    monkeypatch.setenv("STALE_DIR_MAX_AGE_SECONDS", "800")
    assert load_settings().stale_dir_max_age_seconds == 800


def test_production_rejects_debug(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "LOG_LEVEL=DEBUG is not allowed" in _problems(info)


def test_production_requires_explicit_temp_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", FAKE_BOT_TOKEN)
    monkeypatch.setenv("PSEUDONYM_KEY", FAKE_PSEUDONYM_KEY)
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "TEMP_ROOT must be set explicitly" in _problems(info)


def test_production_requires_explicit_data_dir(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATA_DIR")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "DATA_DIR" in _problems(info)


@pytest.mark.parametrize("inside", ["same", "data_in_temp", "temp_in_data"])
def test_data_dir_and_temp_root_are_disjoint(
    valid_env: Path, monkeypatch: pytest.MonkeyPatch, inside: str
) -> None:
    if inside == "same":
        monkeypatch.setenv("DATA_DIR", str(valid_env))
    elif inside == "data_in_temp":
        monkeypatch.setenv("DATA_DIR", str(valid_env / "data"))
    else:
        monkeypatch.setenv("DATA_DIR", str(valid_env.parent))
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "DATA_DIR" in _problems(info)


def test_user_id_lists(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_USER_IDS", " 11, 22 ,33")
    monkeypatch.setenv("ADMIN_USER_IDS", "99")
    settings = load_settings()
    assert settings.allowed_user_ids == frozenset({11, 22, 33})
    assert settings.is_allowed(22)
    assert settings.is_allowed(99)
    assert not settings.is_allowed(44)
    assert settings.is_admin(99)
    assert not settings.is_admin(11)
    summary = settings.public_summary()
    assert summary["access_mode"] == "allow_list"
    assert summary["allowed_user_count"] == 3
    assert "11" not in str(summary)


def test_empty_allow_list_is_public(valid_env: Path) -> None:
    settings = load_settings()
    assert settings.is_allowed(12345)
    assert settings.public_summary()["access_mode"] == "public"


@pytest.mark.parametrize("value", ["abc", "0", "-5", "1,,2x", str(2**53)])
def test_invalid_user_ids(valid_env: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ALLOWED_USER_IDS", value)
    with pytest.raises(ConfigError) as info:
        load_settings()
    assert "ALLOWED_USER_IDS" in _problems(info)
    assert value not in _problems(info) or value == "0"


def test_production_valid(valid_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    assert load_settings().app_env == "production"


def test_secrets_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "bot_token").write_text(FAKE_BOT_TOKEN)
    (secrets_dir / "pseudonym_key").write_text(FAKE_PSEUDONYM_KEY)
    s = load_settings(secrets_dir=secrets_dir)
    assert s.bot_token.get_secret_value() == FAKE_BOT_TOKEN
    assert s.pseudonym_key.get_secret_value() == FAKE_PSEUDONYM_KEY


def test_env_overrides_secrets_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "bot_token").write_text("111111111:FromSecretsFileFakeToken_abcdefghij")
    (secrets_dir / "pseudonym_key").write_text(FAKE_PSEUDONYM_KEY)
    monkeypatch.setenv("BOT_TOKEN", FAKE_BOT_TOKEN)
    assert load_settings(secrets_dir=secrets_dir).bot_token.get_secret_value() == FAKE_BOT_TOKEN


def test_settings_class_direct_validation_hides_input() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as info:
        Settings(bot_token="123:SECRET-INPUT", pseudonym_key="x")
    assert "SECRET-INPUT" not in str(info.value)
