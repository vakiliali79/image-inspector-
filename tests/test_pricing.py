"""Usage and cost estimation (Plan §9): pricing versions, rounding, unknown usage, the
usage line, the per-attempt rows and the aggregates."""

import sqlite3
from pathlib import Path

import pytest

from image_inspector import pricing
from image_inspector.bot import messages_fa as fa
from image_inspector.bot.storage_bridge import price_only, totals
from image_inspector.storage.db import DB_FILENAME, Database
from image_inspector.vision.client import AttemptUsage, usage_of

MODEL = "vision-model"
T = 1_767_225_600.0  # 2026-01-01T00:00:00Z


def version(**kw: object) -> pricing.PricingVersion:
    base: dict[str, object] = {
        "id": 1, "model": MODEL, "valid_from": 0.0, "valid_to": None,
        "input_hit": 70_000, "input_miss": 270_000, "output": 1_100_000,
    }  # fmt: skip
    base.update(kw)
    return pricing.PricingVersion(**base)  # type: ignore[arg-type]


def test_estimate_with_cache_split_rounds_up() -> None:
    cost = pricing.estimate_micro(
        version(), at=T, prompt_tokens=1000, completion_tokens=500,
        cache_hit_tokens=400, cache_miss_tokens=600,
    )  # fmt: skip
    # (400 x 0.07 + 600 x 0.27 + 500 x 1.10) micro-USD = 28 + 162 + 550 = 740
    assert cost == 740
    assert pricing.estimate_micro(
        version(), at=T, prompt_tokens=1, completion_tokens=0,
        cache_hit_tokens=1, cache_miss_tokens=0,
    ) == 1  # 0.07 micro-USD rounds up, never down to 0  # fmt: skip


def test_without_cache_split_all_input_is_a_miss() -> None:
    cost = pricing.estimate_micro(
        version(), at=T, prompt_tokens=1000, completion_tokens=0,
        cache_hit_tokens=None, cache_miss_tokens=None,
    )  # fmt: skip
    assert cost == 270  # the higher price: never an under-estimate


@pytest.mark.parametrize(("prompt", "completion"), [(None, 10), (10, None), (None, None)])
def test_unknown_usage_is_unknown_cost_not_zero(prompt: int | None, completion: int | None) -> None:
    assert pricing.estimate_micro(
        version(), at=T, prompt_tokens=prompt, completion_tokens=completion,
        cache_hit_tokens=None, cache_miss_tokens=None,
    ) is None  # fmt: skip
    assert pricing.estimate_micro(
        None, at=T, prompt_tokens=1, completion_tokens=1,
        cache_hit_tokens=None, cache_miss_tokens=None,
    ) is None  # no pricing version: unknown  # fmt: skip


def test_offpeak_window_including_midnight_wrap() -> None:
    v = version(offpeak_start_minute=16 * 60 + 30, offpeak_end_minute=30,
                offpeak_input_hit=1, offpeak_input_miss=2, offpeak_output=3)  # fmt: skip
    assert v.prices_at(T + 17 * 3600) == (1, 2, 3)
    assert v.prices_at(T + 15 * 60) == (1, 2, 3)  # 00:15, after the wrap
    assert v.prices_at(T + 12 * 3600) == (70_000, 270_000, 1_100_000)


def test_format_usd() -> None:
    assert pricing.format_usd(500) == "0.0005"
    assert pricing.format_usd(1_000_000) == "1"
    assert pricing.format_usd(0) == "0"
    assert pricing.format_usd(None) is None


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    db = Database(tmp_path / "data" / DB_FILENAME)
    db.open()
    return db.connection


def _insert(conn: sqlite3.Connection, valid_from: float, valid_to: float | None, miss: int) -> None:
    conn.execute(
        "INSERT INTO pricing_versions (model, currency, valid_from, valid_to,"
        " input_hit_per_m_micro, input_miss_per_m_micro, output_per_m_micro, source,"
        " checked_on, created_at) VALUES (?, 'USD', ?, ?, 1, ?, 1, 'official page',"
        " '2026-12-09', 0)",
        (MODEL, valid_from, valid_to, miss),
    )


def test_version_selection_and_immutability(conn: sqlite3.Connection) -> None:
    _insert(conn, T, T + 100, 10)
    _insert(conn, T + 100, None, 20)
    assert pricing.select(conn, MODEL, T - 1) is None
    v1, v2 = pricing.select(conn, MODEL, T + 50), pricing.select(conn, MODEL, T + 100)
    assert v1 is not None
    assert v1.input_miss == 10
    assert v2 is not None
    assert v2.input_miss == 20
    assert pricing.select(conn, "other-model", T + 200) is None
    with pytest.raises(sqlite3.IntegrityError, match="never edited"):
        conn.execute("UPDATE pricing_versions SET input_miss_per_m_micro = 0")
    with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
        conn.execute("DELETE FROM pricing_versions")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO pricing_versions (model, currency, valid_from, input_hit_per_m_micro,"
            " input_miss_per_m_micro, output_per_m_micro, source, checked_on, created_at)"
            " VALUES ('m', 'EUR', 0, 1, 1, 1, 's', 'd', 0)"
        )


def _attempt(n: int, prompt: int | None, completion: int | None) -> AttemptUsage:
    total = None if prompt is None or completion is None else prompt + completion
    return AttemptUsage(
        attempt=n, outcome="ok" if n > 1 else "timeout", duration_ms=10, prompt_tokens=prompt,
        completion_tokens=completion, total_tokens=total, cache_hit_tokens=None,
        cache_miss_tokens=None, reasoning_tokens=None,
    )  # fmt: skip


def test_retries_are_priced_separately_and_unknown_counted_apart(
    conn: sqlite3.Connection,
) -> None:
    _insert(conn, 0, None, 1_000_000)  # 1 USD per million input tokens
    priced = price_only(conn, MODEL, T, (_attempt(1, None, None), _attempt(2, 1000, 10)))
    assert [p.cost_micro for p in priced] == [None, 1001]
    t = totals(priced)
    assert (t.input_tokens, t.output_tokens, t.cost_micro, t.cost_unknown) == (1000, 10, 1001, 1)


def test_usage_line_shows_unknown_never_zero() -> None:
    line = fa.usage_line(attempt=1, attempts=2, input_tokens=None, output_tokens=None,
                         total_tokens=None, cost_usd=None)  # fmt: skip
    assert fa.UNKNOWN in line
    assert " 0 " not in line
    assert "تلاش 1" in line


def test_usage_of_reads_cache_split_and_tolerates_missing_usage() -> None:
    body = (
        b'{"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,'
        b' "prompt_cache_hit_tokens": 4, "prompt_cache_miss_tokens": 6,'
        b' "completion_tokens_details": {"reasoning_tokens": 2}}}'
    )
    assert usage_of(body) == {
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
        "cache_hit_tokens": 4, "cache_miss_tokens": 6, "reasoning_tokens": 2,
    }  # fmt: skip
    assert set(usage_of(b"{}").values()) == {None}
    assert set(usage_of(b"not json").values()) == {None}


def test_aggregates_survive_without_content(tmp_path: Path) -> None:
    db = Database(tmp_path / "data" / DB_FILENAME)
    db.open()
    key = "d" * 64
    db.record_job(key, status="ok", error_code=None, duration_ms=5, input_tokens=100,
                  output_tokens=20, cost_micro=300, cost_unknown=1)  # fmt: skip
    db.record_job(key, status="ok", error_code=None, duration_ms=5, input_tokens=1,
                  output_tokens=2, cost_micro=3, cost_unknown=0)  # fmt: skip
    row = db.connection.execute(
        "SELECT input_tokens, output_tokens, cost_micro, cost_unknown FROM user_daily_usage"
    ).fetchone()
    assert tuple(row) == (101, 22, 303, 1)
    glob = db.connection.execute(
        "SELECT input_tokens, output_tokens, cost_micro, cost_unknown FROM global_daily_stats"
    ).fetchone()
    assert tuple(glob) == (101, 22, 303, 1)
    db.close()


def test_pricing_cli_add_and_list(
    valid_env: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert pricing.main([
        "add", "--model", MODEL, "--valid-from", "2026-12-01T00:00:00Z",
        "--input-hit", "0.07", "--input-miss", "0.27", "--output", "1.10",
        "--source", "https://example.invalid/pricing", "--checked-on", "2026-12-09",
    ]) == 0  # fmt: skip
    assert pricing.main(["list"]) == 0
    out = capsys.readouterr().out
    assert MODEL in out
    assert "270000" in out
    with pytest.raises(SystemExit):
        pricing.main(["add", "--model", MODEL, "--valid-from", "x", "--input-hit", "1",
                      "--input-miss", "1", "--output", "1", "--source", "s",
                      "--checked-on", "d"])  # fmt: skip
