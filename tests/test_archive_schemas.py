from datetime import UTC, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq

import polymarket_dashboard.archive as archive
from polymarket_dashboard.archive.schemas import (
    ALL_SCHEMAS,
    DECIMAL_TYPE,
    SCHEMA_VERSION,
    TRADES_SCHEMA,
    table_from_rows,
)


def test_every_archive_schema_is_explicit_versioned_and_uses_safe_value_types():
    assert set(ALL_SCHEMAS) == {
        "match",
        "events",
        "markets",
        "outcomes",
        "prices",
        "price_quality",
        "trades",
        "rejections",
        "catalog",
    }

    for name, schema in ALL_SCHEMAS.items():
        assert schema.metadata == {
            b"polymarket.archive.schema_version": SCHEMA_VERSION.encode("ascii"),
            b"polymarket.archive.table": name.encode("ascii"),
        }
        for field in schema:
            if pa.types.is_timestamp(field.type):
                assert field.type == pa.timestamp("us", tz="UTC")
            if field.name in {
                "line",
                "tick_size",
                "price",
                "size",
                "volume",
                "coverage",
            }:
                assert field.type == DECIMAL_TYPE


def test_empty_trades_round_trip_preserves_the_exact_schema(tmp_path):
    path = tmp_path / "trades.parquet"
    table = table_from_rows("trades", [])

    pq.write_table(table, path, compression="zstd")
    restored = pq.read_table(path)

    assert table.schema.equals(TRADES_SCHEMA, check_metadata=True)
    assert restored.schema.equals(TRADES_SCHEMA, check_metadata=True)
    assert restored.num_rows == 0
    assert pq.ParquetFile(path).metadata.row_group(0).column(0).compression == "ZSTD"


def test_rows_round_trip_utc_timestamps_and_fixed_point_decimals(tmp_path):
    path = tmp_path / "prices.parquet"
    observed = datetime(2026, 7, 21, 12, 0, tzinfo=UTC)
    table = table_from_rows(
        "prices",
        [
            {
                "match_id": "event-1",
                "market_id": "market-1",
                "token_id": "token-1",
                "timestamp_utc": observed,
                "price": Decimal("0.420000000000000001"),
                "source": "clob_prices_history",
            }
        ],
    )

    pq.write_table(table, path, compression="zstd")
    row = pq.read_table(path).to_pylist()[0]

    assert row["timestamp_utc"] == observed
    assert row["price"] == Decimal("0.420000000000000001")


def test_storage_contract_has_a_package_level_public_api():
    assert archive.SCHEMA_VERSION == "2"
    assert archive.EVENTS_SCHEMA.names[:3] == ["match_id", "event_id", "title"]
    assert archive.PRICE_QUALITY_SCHEMA.names[:3] == [
        "match_id",
        "market_id",
        "token_id",
    ]
    assert archive.MatchPartitionData.__name__ == "MatchPartitionData"
    assert archive.ArchiveReader.__name__ == "ArchiveReader"
    assert archive.write_match_partition.__name__ == "write_match_partition"
    assert archive.append_audit_rejections.__name__ == "append_audit_rejections"
    assert archive.rebuild_catalog.__name__ == "rebuild_catalog"
