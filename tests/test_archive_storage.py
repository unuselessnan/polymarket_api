import hashlib
import json
import os
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

import polymarket_dashboard.archive.storage as archive_storage
from polymarket_dashboard.archive.schemas import ALL_SCHEMAS, CATALOG_SCHEMA, SCHEMA_VERSION
from polymarket_dashboard.archive.storage import (
    ArchiveReader,
    MatchPartitionData,
    PartitionIntegrityError,
    RejectionRecord,
    partition_path,
    read_verified_table,
    rebuild_catalog,
    verify_match_partition,
    write_match_partition,
)

NOW = datetime(2026, 7, 21, 15, 0, tzinfo=UTC)


def sample_data(*, price: str = "0.42", trades=()) -> MatchPartitionData:
    match_id = "event-123"
    kickoff = NOW - timedelta(hours=2)
    finished = NOW
    window_start = kickoff - timedelta(minutes=30)
    return MatchPartitionData(
        competition="epl",
        match_id=match_id,
        kickoff_utc=kickoff,
        finished_utc=finished,
        window_start_utc=window_start,
        window_end_utc=finished,
        match={
            "competition": "epl",
            "match_id": match_id,
            "game_id": "game-123",
            "root_event_id": match_id,
            "root_slug": "arsenal-chelsea",
            "title": "Arsenal vs Chelsea",
            "kickoff_utc": kickoff,
            "finished_utc": finished,
            "window_start_utc": window_start,
            "window_end_utc": finished,
            "closed": True,
            "finished_source": "finishedTimestamp",
            "generated_utc": NOW + timedelta(minutes=1),
        },
        markets=(
            {
                "match_id": match_id,
                "market_id": "market-1",
                "condition_id": "condition-1",
                "question": "Will Arsenal win?",
                "slug": "arsenal-win",
                "family": "moneyline",
                "line": None,
                "tick_size": Decimal("0.01"),
                "volume": Decimal("123.45"),
                "order_book_enabled": True,
                "accepted": True,
            },
        ),
        outcomes=(
            {
                "match_id": match_id,
                "market_id": "market-1",
                "outcome_index": 0,
                "outcome_label": "Yes",
                "token_id": "token-yes",
                "selected": True,
            },
        ),
        prices=(
            {
                "match_id": match_id,
                "market_id": "market-1",
                "token_id": "token-yes",
                "timestamp_utc": window_start,
                "price": Decimal(price),
                "source": "clob_prices_history",
            },
        ),
        trades=tuple(trades),
        rejections=(
            RejectionRecord(
                competition="epl",
                match_id=match_id,
                event_id=match_id,
                market_id="rejected-market",
                token_id=None,
                scope="market",
                reason_code="missing_family",
                raw_count=None,
                accepted_count=None,
                rejected_count=1,
                expected_minutes=None,
                coverage=None,
                max_gap_minutes=None,
                entry_present=None,
                anomaly_count=None,
                observed_utc=NOW,
            ),
        ),
    )


def remap_match(data: MatchPartitionData, match_id: str) -> MatchPartitionData:
    def remap(row):
        return {**dict(row), "match_id": match_id}

    return replace(
        data,
        match_id=match_id,
        match=remap(data.match),
        markets=tuple(map(remap, data.markets)),
        outcomes=tuple(map(remap, data.outcomes)),
        prices=tuple(map(remap, data.prices)),
        trades=tuple(map(remap, data.trades)),
        rejections=tuple(
            replace(record, match_id=match_id, event_id=match_id)
            for record in data.rejections
        ),
    )


@pytest.mark.parametrize(
    ("competition", "match_id"),
    [("../epl", "event"), ("epl/other", "event"), ("epl", "../event"), ("epl", "a\\b")],
)
def test_partition_path_rejects_traversal_and_separators(
    tmp_path, competition, match_id
):
    with pytest.raises(ValueError, match="unsafe_path_component"):
        partition_path(tmp_path, competition, 2026, match_id)


def test_write_builds_exact_verified_partition_with_checksums_and_zstd(tmp_path):
    result = write_match_partition(tmp_path, sample_data())
    expected = (
        tmp_path
        / "dataset"
        / "competition=epl"
        / "kickoff_year=2026"
        / "match_id=event-123"
    )

    assert result.disposition == "written"
    assert result.path == expected
    assert result.verification.valid
    assert {path.name for path in expected.iterdir()} == {
        "manifest.json",
        "match.parquet",
        "events.parquet",
        "markets.parquet",
        "outcomes.parquet",
        "prices.parquet",
        "price_quality.parquet",
        "trades.parquet",
    }

    manifest = json.loads((expected / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == SCHEMA_VERSION
    assert manifest["status"] == "complete"
    assert manifest["competition"] == "epl"
    assert manifest["match_id"] == "event-123"
    assert manifest["game_id"] == "game-123"
    assert manifest["root_slug"] == "arsenal-chelsea"
    assert manifest["kickoff_year"] == 2026
    assert manifest["official_window"] == {
        "start_utc": "2026-07-21T12:30:00Z",
        "end_utc": "2026-07-21T15:00:00Z",
    }
    assert manifest["accepted_market_count"] == 1
    assert manifest["rejected_market_count"] == 1
    assert set(manifest["official_sources"]) == {
        "match",
        "events",
        "markets",
        "outcomes",
        "prices",
        "price_quality",
        "trades",
    }

    for table_name in (
        "match",
        "events",
        "markets",
        "outcomes",
        "prices",
        "price_quality",
        "trades",
    ):
        filename = f"{table_name}.parquet"
        path = expected / filename
        metadata = manifest["files"][filename]
        assert metadata["bytes"] == path.stat().st_size
        assert metadata["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert metadata["rows"] == pq.ParquetFile(path).read().num_rows
        assert pq.read_schema(path).equals(ALL_SCHEMAS[table_name], check_metadata=True)
        parquet_metadata = pq.ParquetFile(path).metadata
        for row_group in range(parquet_metadata.num_row_groups):
            for column in range(parquet_metadata.row_group(row_group).num_columns):
                assert parquet_metadata.row_group(row_group).column(column).compression == "ZSTD"

    verification = verify_match_partition(expected)
    assert verification.valid
    assert verification.issues == ()


def test_write_quantizes_repeating_coverage_and_preserves_exact_counts(tmp_path):
    coverage = Decimal(150) / Decimal(151)
    data = replace(
        sample_data(),
        price_quality=(
            {
                "match_id": "event-123",
                "market_id": "market-1",
                "token_id": "token-yes",
                "raw_count": 150,
                "accepted_count": 150,
                "neutral_rejected_count": 0,
                "expected_minutes": 151,
                "missing_minutes": 1,
                "coverage": coverage,
                "max_gap_minutes": 1,
                "entry_present": True,
                "anomaly_count": 0,
            },
        ),
    )

    result = write_match_partition(tmp_path, data)
    row = read_verified_table(result.path, "price_quality").to_pylist()[0]

    assert result.verification.valid
    assert row["coverage"] == Decimal("0.993377483443708609")
    assert row["accepted_count"] == 150
    assert row["expected_minutes"] == 151


def test_verification_rejects_semantically_tampered_manifest(tmp_path):
    partition = write_match_partition(tmp_path, sample_data()).path
    manifest_path = partition / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["accepted_market_count"] = 99
    manifest["kickoff_utc"] = "not-a-utc-timestamp"
    manifest["official_sources"]["prices"] = "local_copy"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    verification = verify_match_partition(partition)

    assert not verification.valid
    assert {issue.code for issue in verification.issues} >= {
        "accepted_market_count_mismatch",
        "invalid_manifest_timestamp",
        "official_source_mismatch",
    }


def test_write_refuses_match_rows_whose_identity_disagrees_with_the_partition(tmp_path):
    data = sample_data()
    mismatched_match = dict(data.match)
    mismatched_match["match_id"] = "different-event"

    with pytest.raises(PartitionIntegrityError, match="match_identity_mismatch"):
        write_match_partition(tmp_path, replace(data, match=mismatched_match))

    assert not partition_path(tmp_path, "epl", 2026, "event-123").exists()


def test_verification_reports_missing_extra_checksum_and_schema_tampering(tmp_path):
    missing_partition = write_match_partition(tmp_path / "missing", sample_data()).path
    (missing_partition / "trades.parquet").unlink()
    (missing_partition / "unexpected.txt").write_text("extra", encoding="utf-8")
    missing_result = verify_match_partition(missing_partition)
    assert {issue.code for issue in missing_result.issues} >= {"file_missing", "extra_file"}

    checksum_partition = write_match_partition(tmp_path / "checksum", sample_data()).path
    with (checksum_partition / "prices.parquet").open("ab") as stream:
        stream.write(b"tampered")
    checksum_result = verify_match_partition(checksum_partition)
    assert {issue.code for issue in checksum_result.issues} >= {
        "byte_size_mismatch",
        "checksum_mismatch",
    }

    schema_partition = write_match_partition(tmp_path / "schema", sample_data()).path
    prices_path = schema_partition / "prices.parquet"
    prices = pq.ParquetFile(prices_path).read().replace_schema_metadata(None)
    pq.write_table(prices, prices_path, compression="zstd")
    manifest_path = schema_partition / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["prices.parquet"] = {
        "rows": prices.num_rows,
        "bytes": prices_path.stat().st_size,
        "sha256": hashlib.sha256(prices_path.read_bytes()).hexdigest(),
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    schema_result = verify_match_partition(schema_partition)
    assert "schema_mismatch" in {issue.code for issue in schema_result.issues}


def test_existing_valid_partition_is_an_idempotent_skip(tmp_path):
    first = write_match_partition(tmp_path, sample_data(price="0.42"))
    second = write_match_partition(tmp_path, sample_data(price="0.91"))

    price = pq.ParquetFile(first.path / "prices.parquet").read().to_pylist()[0]["price"]
    assert second.disposition == "skipped"
    assert second.path == first.path
    assert price == Decimal("0.420000000000000000")


def test_writer_or_initial_rename_failure_never_exposes_a_partial_partition(tmp_path):
    target = partition_path(tmp_path, "epl", 2026, "event-123")

    def failing_writer(table, path):
        if path.name == "outcomes.parquet":
            raise OSError("injected writer failure")
        pq.write_table(table, path, compression="zstd")

    with pytest.raises(OSError, match="injected writer failure"):
        write_match_partition(tmp_path, sample_data(), parquet_writer=failing_writer)
    assert not target.exists()

    def failing_replace(source, destination):
        raise OSError("injected rename failure")

    with pytest.raises(OSError, match="injected rename failure"):
        write_match_partition(tmp_path, sample_data(), replace=failing_replace)
    assert not target.exists()


def test_non_zstd_writer_is_rejected_before_the_partition_is_installed(tmp_path):
    target = partition_path(tmp_path, "epl", 2026, "event-123")

    def wrong_compression_writer(table, path):
        pq.write_table(table, path, compression="snappy")

    with pytest.raises(PartitionIntegrityError, match="compression_mismatch"):
        write_match_partition(
            tmp_path, sample_data(), parquet_writer=wrong_compression_writer
        )

    assert not target.exists()


def test_failed_refresh_rolls_the_old_verified_partition_back(tmp_path):
    old = write_match_partition(tmp_path, sample_data(price="0.42"))
    calls = 0

    def fail_new_install(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected replacement failure")
        os.replace(source, destination)

    with pytest.raises(OSError, match="injected replacement failure"):
        write_match_partition(
            tmp_path,
            sample_data(price="0.91"),
            refresh=True,
            replace=fail_new_install,
        )

    verification = verify_match_partition(old.path)
    restored_price = (
        pq.ParquetFile(old.path / "prices.parquet").read().to_pylist()[0]["price"]
    )
    assert verification.valid
    assert restored_price == Decimal("0.420000000000000000")
    assert calls == 3


def test_stale_staging_is_ignored_and_interrupt_cannot_create_formal_data(tmp_path):
    stale = tmp_path / ".staging" / "abandoned" / "match_id=event-123"
    stale.mkdir(parents=True)
    (stale / "manifest.json").write_text('{"status":"building"}', encoding="utf-8")

    result = write_match_partition(tmp_path, sample_data())
    assert result.verification.valid
    assert stale.exists()

    interrupt_root = tmp_path / "interrupt"

    def interrupted_writer(table, path):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_match_partition(
            interrupt_root, sample_data(), parquet_writer=interrupted_writer
        )
    assert not partition_path(interrupt_root, "epl", 2026, "event-123").exists()


def test_catalog_rebuild_includes_only_verified_partitions_and_surfaces_issues(tmp_path):
    valid = write_match_partition(tmp_path, sample_data()).path
    corrupt = write_match_partition(
        tmp_path, remap_match(sample_data(), "event-456")
    ).path
    with (corrupt / "prices.parquet").open("ab") as stream:
        stream.write(b"corrupt")

    result = rebuild_catalog(tmp_path)
    table = pq.ParquetFile(result.path).read()

    assert result.path == tmp_path / "catalog" / "matches.parquet"
    assert result.row_count == 1
    assert len(result.issues) == 1
    assert result.issues[0].path == corrupt
    assert table.schema.equals(CATALOG_SCHEMA, check_metadata=True)
    assert table.to_pylist()[0]["relative_path"] == valid.relative_to(tmp_path).as_posix()
    assert table.to_pylist()[0]["game_id"] == "game-123"
    assert table.to_pylist()[0]["root_slug"] == "arsenal-chelsea"
    assert table.to_pylist()[0]["manifest_sha256"] == hashlib.sha256(
        (valid / "manifest.json").read_bytes()
    ).hexdigest()


def test_verified_reader_refuses_corrupt_incomplete_and_staging_partitions(tmp_path):
    valid = write_match_partition(tmp_path, sample_data()).path
    rebuild_catalog(tmp_path)
    reader = ArchiveReader(tmp_path)

    assert reader.list_catalog().num_rows == 1
    assert reader.read_table("epl", 2026, "event-123", "trades").schema.equals(
        ALL_SCHEMAS["trades"], check_metadata=True
    )

    staging_copy = tmp_path / ".staging" / "copied" / valid.name
    staging_copy.parent.mkdir(parents=True)
    shutil.copytree(valid, staging_copy)
    with pytest.raises(PartitionIntegrityError, match="staging"):
        read_verified_table(staging_copy, "prices")

    incomplete = partition_path(tmp_path, "epl", 2026, "event-incomplete")
    incomplete.mkdir(parents=True)
    (incomplete / "manifest.json").write_text(
        '{"schema_version":"1","status":"building"}', encoding="utf-8"
    )
    with pytest.raises(PartitionIntegrityError, match="partition_invalid"):
        reader.read_table("epl", 2026, "event-incomplete", "prices")

    with (valid / "prices.parquet").open("ab") as stream:
        stream.write(b"tampered")
    with pytest.raises(PartitionIntegrityError, match="partition_invalid"):
        reader.read_table("epl", 2026, "event-123", "prices")
    with pytest.raises(PartitionIntegrityError, match="catalog_partition_invalid"):
        reader.list_catalog()


def test_verified_partition_reader_verifies_once_for_multiple_table_reads(
    tmp_path, monkeypatch
):
    partition = write_match_partition(tmp_path, sample_data()).path
    verify_calls = 0
    original_verify = archive_storage.verify_match_partition

    def counting_verify(path):
        nonlocal verify_calls
        verify_calls += 1
        return original_verify(path)

    monkeypatch.setattr(archive_storage, "verify_match_partition", counting_verify)

    reader = archive_storage.VerifiedPartitionReader.open(partition)

    assert reader.read_table("match").num_rows == 1
    assert reader.read_table("prices").num_rows == 1
    assert verify_calls == 1


def test_verified_partition_reader_rejects_tampered_partition_when_opened(tmp_path):
    partition = write_match_partition(tmp_path, sample_data()).path
    with (partition / "prices.parquet").open("ab") as stream:
        stream.write(b"tampered")

    with pytest.raises(PartitionIntegrityError, match="partition_invalid"):
        archive_storage.VerifiedPartitionReader.open(partition)


def test_verified_partition_reader_rejects_file_replaced_after_open(tmp_path):
    partition = write_match_partition(tmp_path / "original", sample_data()).path
    replacement = write_match_partition(
        tmp_path / "replacement", sample_data(price="0.91")
    ).path
    reader = archive_storage.VerifiedPartitionReader.open(partition)

    shutil.copyfile(replacement / "prices.parquet", partition / "prices.parquet")

    with pytest.raises(PartitionIntegrityError, match="checksum_mismatch:prices"):
        reader.read_table("prices")


def test_verified_partition_reader_uses_immutable_opened_checksum_snapshot(tmp_path):
    partition = write_match_partition(tmp_path / "original", sample_data()).path
    replacement = write_match_partition(
        tmp_path / "replacement", sample_data(price="0.91")
    ).path
    replacement_path = replacement / "prices.parquet"
    reader = archive_storage.VerifiedPartitionReader.open(partition)

    reader.manifest["files"]["prices.parquet"]["sha256"] = hashlib.sha256(
        replacement_path.read_bytes()
    ).hexdigest()
    shutil.copyfile(replacement_path, partition / "prices.parquet")

    with pytest.raises(PartitionIntegrityError, match="checksum_mismatch:prices"):
        reader.read_table("prices")


def test_verified_partition_reader_resolves_relative_path_before_cwd_changes(
    tmp_path, monkeypatch
):
    partition = write_match_partition(tmp_path / "archive", sample_data()).path
    monkeypatch.chdir(tmp_path)
    relative_partition = partition.relative_to(tmp_path)

    reader = archive_storage.VerifiedPartitionReader.open(relative_partition)
    monkeypatch.chdir(tmp_path.parent)

    assert reader.path == partition.resolve()
    assert reader.read_table("prices").num_rows == 1


def test_read_verified_table_rejects_unknown_table_before_verification(
    tmp_path, monkeypatch
):
    verify_calls = 0

    def unexpected_verify(path):
        nonlocal verify_calls
        verify_calls += 1
        raise AssertionError(f"unexpected verification: {path}")

    monkeypatch.setattr(archive_storage, "verify_match_partition", unexpected_verify)

    with pytest.raises(ValueError, match="unknown_partition_table:unknown"):
        read_verified_table(tmp_path, "unknown")

    assert verify_calls == 0
