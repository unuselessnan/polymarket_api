"""Explicit, versioned Arrow schemas for the local match archive."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from types import MappingProxyType
from typing import Any

import pyarrow as pa

SCHEMA_VERSION = "2"
DECIMAL_TYPE = pa.decimal128(38, 18)
_COVERAGE_QUANTUM = Decimal("0.000000000000000001")
UTC_TIMESTAMP = pa.timestamp("us", tz="UTC")


def _schema(name: str, fields: list[pa.Field]) -> pa.Schema:
    return pa.schema(
        fields,
        metadata={
            b"polymarket.archive.schema_version": SCHEMA_VERSION.encode("ascii"),
            b"polymarket.archive.table": name.encode("ascii"),
        },
    )


MATCH_SCHEMA = _schema(
    "match",
    [
        pa.field("competition", pa.string(), nullable=False),
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("game_id", pa.string()),
        pa.field("root_event_id", pa.string()),
        pa.field("root_slug", pa.string()),
        pa.field("title", pa.string(), nullable=False),
        pa.field("kickoff_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("finished_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("window_start_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("window_end_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("closed", pa.bool_(), nullable=False),
        pa.field("ended", pa.bool_()),
        pa.field("score", pa.string()),
        pa.field("volume", DECIMAL_TYPE),
        pa.field("finished_source", pa.string()),
        pa.field("generated_utc", UTC_TIMESTAMP, nullable=False),
    ],
)


EVENTS_SCHEMA = _schema(
    "events",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("title", pa.string(), nullable=False),
        pa.field("slug", pa.string()),
        pa.field("game_id", pa.string()),
        pa.field("series_slug", pa.string()),
        pa.field("series_ids", pa.string()),
        pa.field("start_time", UTC_TIMESTAMP),
        pa.field("finished_time", UTC_TIMESTAMP),
        pa.field("closed", pa.bool_(), nullable=False),
        pa.field("ended", pa.bool_(), nullable=False),
        pa.field("score", pa.string()),
        pa.field("volume", DECIMAL_TYPE),
        pa.field("is_root", pa.bool_(), nullable=False),
    ],
)

MARKETS_SCHEMA = _schema(
    "markets",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("event_id", pa.string()),
        pa.field("market_id", pa.string(), nullable=False),
        pa.field("condition_id", pa.string(), nullable=False),
        pa.field("question", pa.string()),
        pa.field("label", pa.string()),
        pa.field("slug", pa.string()),
        pa.field("family", pa.string(), nullable=False),
        pa.field("market_type", pa.string()),
        pa.field("line", DECIMAL_TYPE),
        pa.field("tick_size", DECIMAL_TYPE),
        pa.field("volume", DECIMAL_TYPE),
        pa.field("order_book_enabled", pa.bool_(), nullable=False),
        pa.field("closed", pa.bool_()),
        pa.field("closed_time", UTC_TIMESTAMP),
        pa.field("accepted", pa.bool_(), nullable=False),
    ],
)

OUTCOMES_SCHEMA = _schema(
    "outcomes",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("market_id", pa.string(), nullable=False),
        pa.field("outcome_index", pa.int32(), nullable=False),
        pa.field("outcome_label", pa.string(), nullable=False),
        pa.field("token_id", pa.string(), nullable=False),
        pa.field("outcome_price", DECIMAL_TYPE),
        pa.field("selected", pa.bool_(), nullable=False),
    ],
)

PRICES_SCHEMA = _schema(
    "prices",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("market_id", pa.string(), nullable=False),
        pa.field("token_id", pa.string(), nullable=False),
        pa.field("timestamp_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("price", DECIMAL_TYPE, nullable=False),
        pa.field("source", pa.string(), nullable=False),
    ],
)


PRICE_QUALITY_SCHEMA = _schema(
    "price_quality",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("market_id", pa.string(), nullable=False),
        pa.field("token_id", pa.string(), nullable=False),
        pa.field("raw_count", pa.int64(), nullable=False),
        pa.field("accepted_count", pa.int64(), nullable=False),
        pa.field("neutral_rejected_count", pa.int64(), nullable=False),
        pa.field("expected_minutes", pa.int64(), nullable=False),
        pa.field("missing_minutes", pa.int64(), nullable=False),
        pa.field("coverage", DECIMAL_TYPE, nullable=False),
        pa.field("max_gap_minutes", pa.int64(), nullable=False),
        pa.field("entry_present", pa.bool_(), nullable=False),
        pa.field("anomaly_count", pa.int64(), nullable=False),
    ],
)

TRADES_SCHEMA = _schema(
    "trades",
    [
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("market_id", pa.string(), nullable=False),
        pa.field("token_id", pa.string(), nullable=False),
        pa.field("trade_id", pa.string(), nullable=False),
        pa.field("transaction_hash", pa.string()),
        pa.field("timestamp_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("side", pa.string(), nullable=False),
        pa.field("outcome_label", pa.string()),
        pa.field("price", DECIMAL_TYPE, nullable=False),
        pa.field("size", DECIMAL_TYPE, nullable=False),
        pa.field("source", pa.string(), nullable=False),
    ],
)

REJECTIONS_SCHEMA = _schema(
    "rejections",
    [
        pa.field("rejection_key", pa.string(), nullable=False),
        pa.field("competition", pa.string(), nullable=False),
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("event_id", pa.string()),
        pa.field("market_id", pa.string()),
        pa.field("token_id", pa.string()),
        pa.field("scope", pa.string(), nullable=False),
        pa.field("reason_code", pa.string(), nullable=False),
        pa.field("raw_count", pa.int64()),
        pa.field("accepted_count", pa.int64()),
        pa.field("rejected_count", pa.int64()),
        pa.field("expected_minutes", pa.int64()),
        pa.field("coverage", DECIMAL_TYPE),
        pa.field("max_gap_minutes", pa.int64()),
        pa.field("entry_present", pa.bool_()),
        pa.field("anomaly_count", pa.int64()),
        pa.field("observed_utc", UTC_TIMESTAMP, nullable=False),
    ],
)

CATALOG_SCHEMA = _schema(
    "catalog",
    [
        pa.field("competition", pa.string(), nullable=False),
        pa.field("kickoff_year", pa.int32(), nullable=False),
        pa.field("match_id", pa.string(), nullable=False),
        pa.field("game_id", pa.string()),
        pa.field("root_slug", pa.string()),
        pa.field("title", pa.string(), nullable=False),
        pa.field("kickoff_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("finished_utc", UTC_TIMESTAMP, nullable=False),
        pa.field("relative_path", pa.string(), nullable=False),
        pa.field("accepted_market_count", pa.int64(), nullable=False),
        pa.field("rejected_market_count", pa.int64(), nullable=False),
        pa.field("price_count", pa.int64(), nullable=False),
        pa.field("trade_count", pa.int64(), nullable=False),
        pa.field("manifest_sha256", pa.string(), nullable=False),
    ],
)

ALL_SCHEMAS: Mapping[str, pa.Schema] = MappingProxyType(
    {
        "match": MATCH_SCHEMA,
        "events": EVENTS_SCHEMA,
        "markets": MARKETS_SCHEMA,
        "outcomes": OUTCOMES_SCHEMA,
        "prices": PRICES_SCHEMA,
        "price_quality": PRICE_QUALITY_SCHEMA,
        "trades": TRADES_SCHEMA,
        "rejections": REJECTIONS_SCHEMA,
        "catalog": CATALOG_SCHEMA,
    }
)


def _decimal(value: Any, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int, float)):
        raise ValueError(f"{field_name}_must_be_decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"{field_name}_must_be_decimal") from error
    if not result.is_finite():
        raise ValueError(f"{field_name}_must_be_finite")
    if field_name == "coverage":
        try:
            return result.quantize(_COVERAGE_QUANTUM, rounding=ROUND_HALF_EVEN)
        except InvalidOperation as error:
            raise ValueError(f"{field_name}_must_fit_decimal") from error
    return result


def _timestamp(value: Any, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name}_must_be_datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name}_must_be_timezone_aware")
    return value.astimezone(UTC)


def table_from_rows(name: str, rows: Iterable[Mapping[str, Any]]) -> pa.Table:
    """Build a table without schema inference, rejecting unknown or missing fields."""
    try:
        schema = ALL_SCHEMAS[name]
    except KeyError as error:
        raise ValueError(f"unknown_archive_table:{name}") from error
    field_names = set(schema.names)
    decimal_names = {
        field.name for field in schema if pa.types.is_decimal(field.type)
    }
    timestamp_names = {
        field.name for field in schema if pa.types.is_timestamp(field.type)
    }
    normalized: list[dict[str, Any]] = []
    for index, source in enumerate(rows):
        if not isinstance(source, Mapping):
            raise ValueError(f"{name}_row_{index}_must_be_mapping")
        unknown = set(source) - field_names
        if unknown:
            raise ValueError(f"{name}_row_{index}_unknown_fields:{sorted(unknown)!r}")
        row = dict(source)
        missing = [
            field.name
            for field in schema
            if not field.nullable and (field.name not in row or row[field.name] is None)
        ]
        if missing:
            raise ValueError(f"{name}_row_{index}_missing_fields:{missing!r}")
        for field_name in decimal_names:
            if field_name in row:
                row[field_name] = _decimal(row[field_name], field_name=field_name)
        for field_name in timestamp_names:
            if field_name in row:
                row[field_name] = _timestamp(row[field_name], field_name=field_name)
        normalized.append(row)
    return pa.Table.from_pylist(normalized, schema=schema)


__all__ = [
    "ALL_SCHEMAS",
    "CATALOG_SCHEMA",
    "DECIMAL_TYPE",
    "EVENTS_SCHEMA",
    "MARKETS_SCHEMA",
    "MATCH_SCHEMA",
    "OUTCOMES_SCHEMA",
    "PRICES_SCHEMA",
    "PRICE_QUALITY_SCHEMA",
    "REJECTIONS_SCHEMA",
    "SCHEMA_VERSION",
    "TRADES_SCHEMA",
    "UTC_TIMESTAMP",
    "table_from_rows",
]
