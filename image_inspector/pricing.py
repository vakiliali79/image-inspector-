"""Pricing versions and estimated cost (Plan §9.2-§9.3).

Prices are entered by the owner in USD from the provider's official pricing source, with
the source and the date checked; this module hard-codes no price. Versions are never
edited (database triggers): a new price is a new version. A cost is an *estimate*:

    cost (micro-USD) = ceil((hit x p_hit + miss x p_miss + output x p_out) / 1,000,000)

with prices in micro-USD per million tokens. When the API does not split cache hits and
misses, every input token is priced as a cache miss (the higher price, never an
under-estimate). Missing usage gives an unknown cost (None), never 0.

    python -m image_inspector.pricing add --model M --valid-from 2026-12-01T00:00:00Z \\
        --input-hit 0.07 --input-miss 0.27 --output 1.10 --source URL --checked-on 2026-12-09
    python -m image_inspector.pricing list
"""

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Final

CURRENCY: Final[str] = "USD"
_MICRO: Final[Decimal] = Decimal(1_000_000)


@dataclass(frozen=True)
class PricingVersion:
    id: int
    model: str
    valid_from: float
    valid_to: float | None
    input_hit: int
    input_miss: int
    output: int
    offpeak_start_minute: int | None = None
    offpeak_end_minute: int | None = None
    offpeak_input_hit: int | None = None
    offpeak_input_miss: int | None = None
    offpeak_output: int | None = None

    def prices_at(self, at: float) -> tuple[int, int, int]:
        start, end = self.offpeak_start_minute, self.offpeak_end_minute
        if (
            start is not None
            and end is not None
            and self.offpeak_input_hit is not None
            and self.offpeak_input_miss is not None
            and self.offpeak_output is not None
        ):
            minute = int(at // 60) % (24 * 60)
            inside = start <= minute < end if start <= end else (minute >= start or minute < end)
            if inside:
                return self.offpeak_input_hit, self.offpeak_input_miss, self.offpeak_output
        return self.input_hit, self.input_miss, self.output


_COLUMNS: Final[str] = (
    "id, model, valid_from, valid_to, input_hit_per_m_micro, input_miss_per_m_micro,"
    " output_per_m_micro, offpeak_start_minute, offpeak_end_minute,"
    " offpeak_input_hit_per_m_micro, offpeak_input_miss_per_m_micro, offpeak_output_per_m_micro"
)


def select(conn: sqlite3.Connection, model: str, at: float) -> PricingVersion | None:
    """The version in force for ``model`` at time ``at`` (latest ``valid_from``)."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM pricing_versions WHERE model = ? AND currency = ?"  # noqa: S608 - fixed column list
        " AND valid_from <= ? AND (valid_to IS NULL OR ? < valid_to)"
        " ORDER BY valid_from DESC, id DESC LIMIT 1",
        (model, CURRENCY, at, at),
    ).fetchone()
    return PricingVersion(*row) if row else None


def estimate_micro(
    version: PricingVersion | None,
    *,
    at: float,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    cache_hit_tokens: int | None,
    cache_miss_tokens: int | None,
) -> int | None:
    """Estimated cost in micro-USD, or None if usage or pricing is unknown."""
    if version is None or prompt_tokens is None or completion_tokens is None:
        return None
    if cache_hit_tokens is not None and cache_miss_tokens is not None:
        hit, miss = cache_hit_tokens, cache_miss_tokens
    else:
        hit, miss = 0, prompt_tokens
    p_hit, p_miss, p_out = version.prices_at(at)
    total = Decimal(hit) * p_hit + Decimal(miss) * p_miss + Decimal(completion_tokens) * p_out
    return int((total / _MICRO).to_integral_value(rounding=ROUND_CEILING))


def format_usd(micro: int | None) -> str | None:
    """'0.0005' for 500 micro-USD; None when unknown."""
    if micro is None:
        return None
    text = f"{Decimal(micro) / _MICRO:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _micro(text: str) -> int:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise SystemExit(f"not a number: {text!r}") from None
    if value < 0 or value > 1000:
        raise SystemExit("prices must be between 0 and 1000 USD per million tokens")
    return int((value * _MICRO).to_integral_value(rounding=ROUND_CEILING))


def _time(text: str) -> float:
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"not an ISO-8601 time: {text!r}") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


def _minute(text: str) -> int:
    hours, _, minutes = text.partition(":")
    if not (hours.isdigit() and minutes.isdigit() and int(hours) < 24 and int(minutes) < 60):
        raise SystemExit(f"not an HH:MM time: {text!r}")
    return int(hours) * 60 + int(minutes)


def add_version(conn: sqlite3.Connection, args: argparse.Namespace, now: float) -> int:
    offpeak = (args.offpeak_start, args.offpeak_end, args.offpeak_input_hit,
               args.offpeak_input_miss, args.offpeak_output)  # fmt: skip
    if any(v is not None for v in offpeak) and not all(v is not None for v in offpeak):
        raise SystemExit("off-peak pricing needs all five --offpeak-* options")
    cursor = conn.execute(
        "INSERT INTO pricing_versions (model, currency, valid_from, valid_to,"
        " input_hit_per_m_micro, input_miss_per_m_micro, output_per_m_micro,"
        " offpeak_start_minute, offpeak_end_minute, offpeak_input_hit_per_m_micro,"
        " offpeak_input_miss_per_m_micro, offpeak_output_per_m_micro, source, checked_on,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            args.model, CURRENCY, _time(args.valid_from),
            _time(args.valid_to) if args.valid_to else None,
            _micro(args.input_hit), _micro(args.input_miss), _micro(args.output),
            _minute(args.offpeak_start) if args.offpeak_start else None,
            _minute(args.offpeak_end) if args.offpeak_end else None,
            _micro(args.offpeak_input_hit) if args.offpeak_input_hit else None,
            _micro(args.offpeak_input_miss) if args.offpeak_input_miss else None,
            _micro(args.offpeak_output) if args.offpeak_output else None,
            args.source, args.checked_on, now,
        ),
    )  # fmt: skip
    return int(cursor.lastrowid or 0)


def main(argv: list[str] | None = None) -> int:
    from image_inspector.config import load_settings
    from image_inspector.errors import ConfigError, StorageError
    from image_inspector.storage.db import DB_FILENAME, Database

    parser = argparse.ArgumentParser(prog="image_inspector.pricing")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="add a new pricing version (USD per million tokens)")
    add.add_argument("--model", required=True)
    add.add_argument("--valid-from", required=True)
    add.add_argument("--valid-to")
    add.add_argument("--input-hit", required=True)
    add.add_argument("--input-miss", required=True)
    add.add_argument("--output", required=True)
    for name in ("start", "end", "input-hit", "input-miss", "output"):
        add.add_argument(f"--offpeak-{name}")
    add.add_argument("--source", required=True, help="official pricing page")
    add.add_argument("--checked-on", required=True, help="date the source was checked")
    sub.add_parser("list", help="list pricing versions")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
        db = Database(Path(settings.data_dir) / DB_FILENAME, read_gid=settings.data_read_gid)
        db.open()
    except (ConfigError, StorageError) as exc:
        print(f"pricing: {exc.message}", file=sys.stderr)
        return 2
    try:
        conn = db.connection
        if args.command == "add":
            version = add_version(conn, args, datetime.now(UTC).timestamp())
            print(f"added pricing version {version}")
            return 0
        for row in conn.execute(
            "SELECT id, model, currency, valid_from, valid_to, input_hit_per_m_micro,"
            " input_miss_per_m_micro, output_per_m_micro, source, checked_on"
            " FROM pricing_versions ORDER BY model, valid_from"
        ):
            print("\t".join("" if v is None else str(v) for v in row))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
