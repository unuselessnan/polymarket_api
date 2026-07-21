from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pyarrow.parquet as pq

from polymarket_dashboard.archive.schemas import REJECTIONS_SCHEMA
from polymarket_dashboard.archive.storage import (
    RejectionRecord,
    append_audit_rejections,
    read_audit_rejections,
)

OBSERVED = datetime(2026, 7, 21, 15, 0, tzinfo=UTC)


def rejection(index: int = 1) -> RejectionRecord:
    return RejectionRecord(
        competition="epl",
        match_id="event-123",
        event_id="event-123",
        market_id=f"market-{index}",
        token_id=f"token-{index}",
        scope="price_history",
        reason_code="coverage_below_minimum",
        raw_count=100,
        accepted_count=80,
        rejected_count=20,
        expected_minutes=100,
        coverage=Decimal("0.8"),
        max_gap_minutes=6,
        entry_present=True,
        anomaly_count=0,
        observed_utc=OBSERVED,
    )


def test_audit_is_schema_bound_atomic_and_idempotently_deduplicated(tmp_path):
    record = rejection()
    first = append_audit_rejections(tmp_path, [record])
    second = append_audit_rejections(tmp_path, [record, record])

    assert first.path == tmp_path / "audit" / "rejections.parquet"
    assert second.row_count == 1
    assert pq.read_schema(first.path).equals(REJECTIONS_SCHEMA, check_metadata=True)
    assert pq.ParquetFile(first.path).metadata.row_group(0).column(0).compression == "ZSTD"
    assert set(REJECTIONS_SCHEMA.names).isdisjoint(
        {"raw_price_rows", "trades", "raw_api_response", "payload", "response"}
    )
    rows = read_audit_rejections(tmp_path).to_pylist()
    assert rows == [record.to_row()]


def test_audit_quantizes_repeating_coverage_and_preserves_exact_counts(tmp_path):
    record = replace(
        rejection(),
        accepted_count=150,
        rejected_count=1,
        expected_minutes=151,
        coverage=Decimal(150) / Decimal(151),
    )

    result = append_audit_rejections(tmp_path, [record])
    row = read_audit_rejections(tmp_path).to_pylist()[0]

    assert result.row_count == 1
    assert row["coverage"] == Decimal("0.993377483443708609")
    assert row["accepted_count"] == 150
    assert row["expected_minutes"] == 151


def test_concurrent_audit_appends_do_not_lose_rows_and_duplicate_keys_update(tmp_path):
    records = [rejection(index) for index in range(20)]
    newer_duplicate = replace(
        records[0],
        coverage=Decimal("0.81"),
        observed_utc=datetime(2026, 7, 21, 15, 1, tzinfo=UTC),
    )

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(
            executor.map(
                lambda item: append_audit_rejections(tmp_path, [item]),
                [*records, newer_duplicate],
            )
        )

    table = read_audit_rejections(tmp_path)
    rows = {row["rejection_key"]: row for row in table.to_pylist()}
    assert table.num_rows == 20
    assert rows[records[0].rejection_key]["coverage"] == Decimal(
        "0.810000000000000000"
    )
    assert rows[records[0].rejection_key]["observed_utc"] == newer_duplicate.observed_utc
