"""Atomic, schema-verified Parquet storage for official match archives."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from .schemas import ALL_SCHEMAS, SCHEMA_VERSION, table_from_rows

_PARQUET_TABLES = (
    "match",
    "events",
    "markets",
    "outcomes",
    "prices",
    "price_quality",
    "trades",
)
_PARTITION_FILES = frozenset(
    {"manifest.json", *(f"{name}.parquet" for name in _PARQUET_TABLES)}
)
_SAFE_COMPONENT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,127})\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class PartitionIntegrityError(RuntimeError):
    """Raised when local archive data does not satisfy its integrity contract."""


@dataclass(frozen=True, slots=True)
class VerificationIssue:
    code: str
    detail: str
    file: str | None = None


@dataclass(frozen=True, slots=True)
class PartitionVerification:
    path: Path
    issues: tuple[VerificationIssue, ...]
    manifest: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))
        object.__setattr__(self, "issues", tuple(self.issues))
        if self.manifest is not None:
            object.__setattr__(self, "manifest", MappingProxyType(dict(self.manifest)))

    @property
    def valid(self) -> bool:
        return not self.issues


@dataclass(frozen=True, slots=True)
class PartitionWriteResult:
    path: Path
    disposition: str
    verification: PartitionVerification


@dataclass(frozen=True, slots=True)
class AuditWriteResult:
    path: Path
    row_count: int


@dataclass(frozen=True, slots=True)
class CatalogPartitionIssue:
    path: Path
    issues: tuple[VerificationIssue, ...]


@dataclass(frozen=True, slots=True)
class CatalogBuildResult:
    path: Path
    row_count: int
    issues: tuple[CatalogPartitionIssue, ...]


@dataclass(frozen=True, slots=True)
class RejectionRecord:
    """Lightweight rejection audit record; raw API rows are deliberately absent."""

    competition: str
    match_id: str
    event_id: str | None
    market_id: str | None
    token_id: str | None
    scope: str
    reason_code: str
    raw_count: int | None
    accepted_count: int | None
    rejected_count: int | None
    expected_minutes: int | None
    coverage: Decimal | None
    max_gap_minutes: int | None
    entry_present: bool | None
    anomaly_count: int | None
    observed_utc: datetime

    @property
    def rejection_key(self) -> str:
        identity = {
            "competition": self.competition,
            "match_id": self.match_id,
            "event_id": self.event_id,
            "market_id": self.market_id,
            "token_id": self.token_id,
            "scope": self.scope,
            "reason_code": self.reason_code,
        }
        encoded = json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_row(self) -> dict[str, Any]:
        return {
            "rejection_key": self.rejection_key,
            "competition": self.competition,
            "match_id": self.match_id,
            "event_id": self.event_id,
            "market_id": self.market_id,
            "token_id": self.token_id,
            "scope": self.scope,
            "reason_code": self.reason_code,
            "raw_count": self.raw_count,
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "expected_minutes": self.expected_minutes,
            "coverage": self.coverage,
            "max_gap_minutes": self.max_gap_minutes,
            "entry_present": self.entry_present,
            "anomaly_count": self.anomaly_count,
            "observed_utc": self.observed_utc,
        }


def _default_sources() -> Mapping[str, str]:
    return {
        "match": "gamma_api",
        "events": "gamma_api",
        "markets": "gamma_api",
        "outcomes": "gamma_api",
        "prices": "clob_prices_history",
        "price_quality": "derived_from_clob_prices_history",
        "trades": "data_api",
    }


@dataclass(frozen=True, slots=True)
class MatchPartitionData:
    competition: str
    match_id: str
    kickoff_utc: datetime
    finished_utc: datetime
    window_start_utc: datetime
    window_end_utc: datetime
    match: Mapping[str, Any]
    markets: Sequence[Mapping[str, Any]]
    outcomes: Sequence[Mapping[str, Any]]
    prices: Sequence[Mapping[str, Any]]
    trades: Sequence[Mapping[str, Any]]
    events: Sequence[Mapping[str, Any]] = ()
    price_quality: Sequence[Mapping[str, Any]] = ()
    rejections: Sequence[RejectionRecord] = ()
    official_sources: Mapping[str, str] = field(default_factory=_default_sources)

    def __post_init__(self) -> None:
        _validate_component(self.competition)
        _validate_component(self.match_id)
        for field_name in (
            "kickoff_utc",
            "finished_utc",
            "window_start_utc",
            "window_end_utc",
        ):
            _require_utc(getattr(self, field_name), field_name=field_name)
        object.__setattr__(self, "match", MappingProxyType(dict(self.match)))
        for field_name in (
            "events",
            "markets",
            "outcomes",
            "prices",
            "price_quality",
            "trades",
        ):
            object.__setattr__(
                self,
                field_name,
                tuple(MappingProxyType(dict(row)) for row in getattr(self, field_name)),
            )
        object.__setattr__(self, "rejections", tuple(self.rejections))
        object.__setattr__(
            self, "official_sources", MappingProxyType(dict(self.official_sources))
        )

    @property
    def table_rows(self) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        return {
            "match": (self.match,),
            "events": self.events,
            "markets": self.markets,
            "outcomes": self.outcomes,
            "prices": self.prices,
            "price_quality": self.price_quality,
            "trades": self.trades,
        }


def _validate_component(value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_COMPONENT.fullmatch(value):
        raise ValueError(f"unsafe_path_component:{value!r}")
    if value in {".", ".."}:
        raise ValueError(f"unsafe_path_component:{value!r}")
    return value


def _validate_year(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 9999:
        raise ValueError(f"invalid_kickoff_year:{value!r}")
    return value


def _require_utc(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name}_must_be_datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name}_must_be_timezone_aware")
    if value.utcoffset().total_seconds() != 0:
        raise ValueError(f"{field_name}_must_be_utc")
    return value.astimezone(UTC)


def partition_path(
    root: str | os.PathLike[str], competition: str, kickoff_year: int, match_id: str
) -> Path:
    competition = _validate_component(competition)
    match_id = _validate_component(match_id)
    kickoff_year = _validate_year(kickoff_year)
    return (
        Path(root)
        / "dataset"
        / f"competition={competition}"
        / f"kickoff_year={kickoff_year:04d}"
        / f"match_id={match_id}"
    )


def _utc_text(value: datetime) -> str:
    return _require_utc(value, field_name="manifest_timestamp").isoformat().replace(
        "+00:00", "Z"
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_parquet(table: pa.Table, path: Path) -> None:
    pq.write_table(table, path, compression="zstd")


def _read_manifest(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("manifest_must_be_object")
    return value


def _parse_manifest_utc(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(field_name)
    try:
        parsed = datetime.fromisoformat(f"{value[:-1]}+00:00")
    except ValueError as error:
        raise ValueError(field_name) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(field_name)
    return parsed.astimezone(UTC)


def _manifest_issues(manifest: Mapping[str, Any]) -> list[VerificationIssue]:
    issues: list[VerificationIssue] = []
    if manifest.get("schema_version") != SCHEMA_VERSION:
        issues.append(VerificationIssue("schema_version_mismatch", "unsupported version"))
    if manifest.get("status") != "complete":
        issues.append(VerificationIssue("incomplete_manifest", "status is not complete"))
    for key in (
        "competition",
        "match_id",
        "game_id",
        "root_slug",
        "finished_source",
        "kickoff_year",
        "title",
        "kickoff_utc",
        "finished_utc",
        "official_window",
        "generated_utc",
        "files",
        "accepted_market_count",
        "rejected_market_count",
        "official_sources",
    ):
        if key not in manifest:
            issues.append(VerificationIssue("manifest_field_missing", key))
    accepted = manifest.get("accepted_market_count")
    if isinstance(accepted, bool) or not isinstance(accepted, int) or accepted < 1:
        issues.append(
            VerificationIssue("no_accepted_markets", "at least one market is required")
        )
    rejected = manifest.get("rejected_market_count")
    if isinstance(rejected, bool) or not isinstance(rejected, int) or rejected < 0:
        issues.append(VerificationIssue("invalid_rejected_market_count", repr(rejected)))
    sources = manifest.get("official_sources")
    if not isinstance(sources, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) or not value
        for key, value in sources.items()
    ):
        issues.append(VerificationIssue("invalid_official_sources", repr(sources)))
    elif not set(_PARQUET_TABLES).issubset(sources):
        issues.append(VerificationIssue("official_source_missing", repr(sorted(sources))))
    elif sources != dict(_default_sources()):
        issues.append(
            VerificationIssue("official_source_mismatch", repr(sources))
        )
    if manifest.get("finished_source") not in {
        "finishedTimestamp",
        "market_closedTime",
    }:
        issues.append(
            VerificationIssue(
                "invalid_finished_source", repr(manifest.get("finished_source"))
            )
        )
    parsed_timestamps: dict[str, datetime] = {}
    for field_name in ("kickoff_utc", "finished_utc", "generated_utc"):
        try:
            parsed_timestamps[field_name] = _parse_manifest_utc(
                manifest.get(field_name), field_name=field_name
            )
        except ValueError:
            issues.append(
                VerificationIssue("invalid_manifest_timestamp", field_name)
            )
    window = manifest.get("official_window")
    if isinstance(window, dict):
        for field_name in ("start_utc", "end_utc"):
            try:
                parsed_timestamps[f"window_{field_name}"] = _parse_manifest_utc(
                    window.get(field_name), field_name=f"official_window.{field_name}"
                )
            except ValueError:
                issues.append(
                    VerificationIssue(
                        "invalid_manifest_timestamp", f"official_window.{field_name}"
                    )
                )
    if {
        "window_start_utc",
        "window_end_utc",
    }.issubset(parsed_timestamps) and (
        parsed_timestamps["window_start_utc"] > parsed_timestamps["window_end_utc"]
    ):
        issues.append(VerificationIssue("invalid_official_window", "start after end"))
    kickoff = parsed_timestamps.get("kickoff_utc")
    if kickoff is not None and manifest.get("kickoff_year") != kickoff.year:
        issues.append(VerificationIssue("kickoff_year_mismatch", str(kickoff.year)))
    return issues


def _path_identity(path: Path) -> tuple[str, int, str]:
    if not path.name.startswith("match_id="):
        raise ValueError("invalid_match_path")
    if not path.parent.name.startswith("kickoff_year="):
        raise ValueError("invalid_year_path")
    if not path.parent.parent.name.startswith("competition="):
        raise ValueError("invalid_competition_path")
    competition = _validate_component(path.parent.parent.name.removeprefix("competition="))
    match_id = _validate_component(path.name.removeprefix("match_id="))
    raw_year = path.parent.name.removeprefix("kickoff_year=")
    if len(raw_year) != 4 or not raw_year.isdigit():
        raise ValueError("invalid_year_path")
    year = _validate_year(int(raw_year))
    return competition, year, match_id


def verify_match_partition(path: str | os.PathLike[str]) -> PartitionVerification:
    """Verify inventory, identity, schemas, row counts, sizes, and checksums."""
    path = Path(path)
    issues: list[VerificationIssue] = []
    manifest: dict[str, Any] | None = None
    if not path.is_dir():
        return PartitionVerification(
            path, (VerificationIssue("partition_missing", "directory does not exist"),)
        )
    inventory = {child.name for child in path.iterdir()}
    missing = _PARTITION_FILES - inventory
    extra = inventory - _PARTITION_FILES
    for name in sorted(missing):
        issues.append(VerificationIssue("file_missing", name, name))
    for name in sorted(extra):
        issues.append(VerificationIssue("extra_file", name, name))
    manifest_path = path / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = _read_manifest(manifest_path)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            issues.append(VerificationIssue("manifest_unreadable", str(error), "manifest.json"))
    if manifest is None:
        return PartitionVerification(path, tuple(issues), None)
    issues.extend(_manifest_issues(manifest))
    try:
        competition, year, match_id = _path_identity(path)
    except ValueError as error:
        issues.append(VerificationIssue("unsafe_partition_path", str(error)))
    else:
        if manifest.get("competition") != competition:
            issues.append(VerificationIssue("competition_path_mismatch", competition))
        if manifest.get("kickoff_year") != year:
            issues.append(VerificationIssue("year_path_mismatch", str(year)))
        if manifest.get("match_id") != match_id:
            issues.append(VerificationIssue("match_path_mismatch", match_id))
    files = manifest.get("files")
    if not isinstance(files, dict):
        issues.append(VerificationIssue("invalid_file_manifest", repr(files)))
        files = {}
    if set(files) != {f"{name}.parquet" for name in _PARQUET_TABLES}:
        issues.append(VerificationIssue("file_manifest_inventory_mismatch", repr(sorted(files))))
    accepted_market_count: int | None = None
    for name in _PARQUET_TABLES:
        filename = f"{name}.parquet"
        file_path = path / filename
        if not file_path.is_file():
            continue
        recorded = files.get(filename)
        if not isinstance(recorded, dict):
            issues.append(VerificationIssue("file_metadata_missing", filename, filename))
            continue
        if recorded.get("bytes") != file_path.stat().st_size:
            issues.append(VerificationIssue("byte_size_mismatch", name, filename))
        recorded_sha = recorded.get("sha256")
        if not isinstance(recorded_sha, str) or not _SHA256.fullmatch(recorded_sha):
            issues.append(VerificationIssue("invalid_recorded_checksum", name, filename))
        elif recorded_sha != _sha256(file_path):
            issues.append(VerificationIssue("checksum_mismatch", name, filename))
        try:
            actual_schema = pq.read_schema(file_path)
            parquet_file = pq.ParquetFile(file_path)
        except (OSError, pa.ArrowException) as error:
            issues.append(VerificationIssue("parquet_unreadable", str(error), filename))
            continue
        if not actual_schema.equals(ALL_SCHEMAS[name], check_metadata=True):
            issues.append(VerificationIssue("schema_mismatch", name, filename))
        if recorded.get("rows") != parquet_file.metadata.num_rows:
            issues.append(VerificationIssue("row_count_mismatch", name, filename))
        compressions = {
            parquet_file.metadata.row_group(row_group).column(column).compression
            for row_group in range(parquet_file.metadata.num_row_groups)
            for column in range(
                parquet_file.metadata.row_group(row_group).num_columns
            )
        }
        if compressions != {"ZSTD"}:
            issues.append(
                VerificationIssue(
                    "compression_mismatch", repr(sorted(compressions)), filename
                )
            )
        if name == "markets" and actual_schema.equals(
            ALL_SCHEMAS[name], check_metadata=True
        ):
            try:
                accepted_market_count = sum(
                    value is True
                    for value in parquet_file.read(columns=["accepted"])
                    .column("accepted")
                    .to_pylist()
                )
            except (OSError, pa.ArrowException) as error:
                issues.append(
                    VerificationIssue("parquet_unreadable", str(error), filename)
                )
        if actual_schema.equals(ALL_SCHEMAS[name], check_metadata=True):
            try:
                table_match_ids = set(
                    parquet_file.read(columns=["match_id"])
                    .column("match_id")
                    .to_pylist()
                )
            except (OSError, pa.ArrowException) as error:
                issues.append(
                    VerificationIssue("parquet_unreadable", str(error), filename)
                )
            else:
                if table_match_ids - {manifest.get("match_id")}:
                    issues.append(
                        VerificationIssue("match_identity_mismatch", name, filename)
                    )
        if name == "match" and actual_schema.equals(
            ALL_SCHEMAS[name], check_metadata=True
        ):
            try:
                rows = parquet_file.read().to_pylist()
            except (OSError, pa.ArrowException) as error:
                issues.append(
                    VerificationIssue("parquet_unreadable", str(error), filename)
                )
            else:
                if len(rows) != 1:
                    issues.append(
                        VerificationIssue("match_row_count_mismatch", str(len(rows)), filename)
                    )
                elif rows[0].get("competition") != manifest.get("competition"):
                    issues.append(
                        VerificationIssue("match_identity_mismatch", "competition", filename)
                    )
    if (
        accepted_market_count is not None
        and manifest.get("accepted_market_count") != accepted_market_count
    ):
        issues.append(
            VerificationIssue(
                "accepted_market_count_mismatch", str(accepted_market_count)
            )
        )
    return PartitionVerification(path, tuple(issues), manifest)


def _build_manifest(data: MatchPartitionData, partition: Path) -> dict[str, Any]:
    file_metadata: dict[str, dict[str, Any]] = {}
    for name in _PARQUET_TABLES:
        path = partition / f"{name}.parquet"
        file_metadata[path.name] = {
            "rows": pq.ParquetFile(path).metadata.num_rows,
            "bytes": path.stat().st_size,
            "sha256": _sha256(path),
        }
    accepted_market_count = sum(row.get("accepted") is True for row in data.markets)
    rejected_market_ids = {
        record.market_id
        for record in data.rejections
        if record.scope == "market" and record.market_id is not None
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "competition": data.competition,
        "match_id": data.match_id,
        "game_id": data.match.get("game_id"),
        "root_slug": data.match.get("root_slug"),
        "finished_source": data.match.get("finished_source"),
        "kickoff_year": data.kickoff_utc.year,
        "title": data.match.get("title"),
        "kickoff_utc": _utc_text(data.kickoff_utc),
        "finished_utc": _utc_text(data.finished_utc),
        "official_window": {
            "start_utc": _utc_text(data.window_start_utc),
            "end_utc": _utc_text(data.window_end_utc),
        },
        "generated_utc": _utc_text(data.match["generated_utc"]),
        "files": file_metadata,
        "accepted_market_count": accepted_market_count,
        "rejected_market_count": len(rejected_market_ids),
        "official_sources": dict(data.official_sources),
    }


def _write_staged_partition(
    partition: Path,
    data: MatchPartitionData,
    *,
    parquet_writer: Callable[[pa.Table, Path], None],
) -> PartitionVerification:
    partition.mkdir(parents=True, exist_ok=False)
    for name, rows in data.table_rows.items():
        table = table_from_rows(name, rows)
        path = partition / f"{name}.parquet"
        parquet_writer(table, path)
        restored_schema = pq.read_schema(path)
        restored_rows = pq.ParquetFile(path).metadata.num_rows
        if not restored_schema.equals(ALL_SCHEMAS[name], check_metadata=True):
            raise PartitionIntegrityError(f"staged_schema_mismatch:{name}")
        if restored_rows != table.num_rows:
            raise PartitionIntegrityError(f"staged_row_count_mismatch:{name}")
    manifest = _build_manifest(data, partition)
    if _manifest_issues(manifest):
        raise PartitionIntegrityError("invalid_staged_manifest")
    with (partition / "manifest.json").open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    verification = verify_match_partition(partition)
    if not verification.valid:
        codes = ",".join(issue.code for issue in verification.issues)
        raise PartitionIntegrityError(f"staged_partition_invalid:{codes}")
    return verification


def write_match_partition(
    root: str | os.PathLike[str],
    data: MatchPartitionData,
    *,
    refresh: bool = False,
    parquet_writer: Callable[[pa.Table, Path], None] | None = None,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], Any] | None = None,
) -> PartitionWriteResult:
    """Build and verify a complete match before atomically exposing it."""
    root = Path(root)
    target = partition_path(root, data.competition, data.kickoff_utc.year, data.match_id)
    if target.exists() and not refresh:
        verification = verify_match_partition(target)
        if not verification.valid:
            raise PartitionIntegrityError("existing_partition_is_invalid")
        return PartitionWriteResult(target, "skipped", verification)

    writer = parquet_writer or _write_parquet
    replace_path = replace or os.replace
    build_root = root / ".staging" / f"build-{uuid.uuid4().hex}"
    staged = partition_path(
        build_root, data.competition, data.kickoff_utc.year, data.match_id
    )
    backup = build_root / "backup" / target.name
    keep_build_root = False
    try:
        _write_staged_partition(staged, data, parquet_writer=writer)
        target.parent.mkdir(parents=True, exist_ok=True)
        disposition = "written"
        if target.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            replace_path(target, backup)
            try:
                replace_path(staged, target)
            except BaseException:
                try:
                    replace_path(backup, target)
                except BaseException:
                    keep_build_root = True
                    raise
                raise
            disposition = "refreshed"
            shutil.rmtree(backup)
        else:
            replace_path(staged, target)
        verification = verify_match_partition(target)
        if not verification.valid:
            raise PartitionIntegrityError("installed_partition_is_invalid")
        return PartitionWriteResult(target, disposition, verification)
    finally:
        if build_root.exists() and not keep_build_root:
            shutil.rmtree(build_root)


_AUDIT_LOCKS_GUARD = threading.Lock()
_AUDIT_LOCKS: dict[str, threading.Lock] = {}


def _audit_lock(root: Path) -> threading.Lock:
    key = os.path.normcase(str(root.resolve()))
    with _AUDIT_LOCKS_GUARD:
        return _AUDIT_LOCKS.setdefault(key, threading.Lock())


def _verified_audit_table(path: Path) -> pa.Table:
    if not path.is_file():
        raise PartitionIntegrityError("audit_file_missing")
    try:
        with closing(pq.ParquetFile(path)) as parquet_file:
            schema = parquet_file.schema_arrow
            table = parquet_file.read()
    except (OSError, pa.ArrowException) as error:
        raise PartitionIntegrityError("audit_file_unreadable") from error
    expected = ALL_SCHEMAS["rejections"]
    if not schema.equals(expected, check_metadata=True) or not table.schema.equals(
        expected, check_metadata=True
    ):
        raise PartitionIntegrityError("audit_schema_mismatch")
    return table


def append_audit_rejections(
    root: str | os.PathLike[str],
    records: Iterable[RejectionRecord],
    *,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], Any] | None = None,
) -> AuditWriteResult:
    """Atomically append lightweight audit rows with deterministic-key deduplication."""
    root = Path(root)
    incoming = tuple(records)
    if any(not isinstance(record, RejectionRecord) for record in incoming):
        raise ValueError("audit_records_must_be_rejection_records")
    path = root / "audit" / "rejections.parquet"
    with _audit_lock(root):
        existing_rows = _verified_audit_table(path).to_pylist() if path.exists() else []
        rows_by_key = {row["rejection_key"]: row for row in existing_rows}
        for record in incoming:
            row = record.to_row()
            previous = rows_by_key.get(record.rejection_key)
            if previous is None or previous["observed_utc"] <= record.observed_utc:
                rows_by_key[record.rejection_key] = row
        table = table_from_rows(
            "rejections", (rows_by_key[key] for key in sorted(rows_by_key))
        )
        stage_root = root / ".staging" / f"audit-{uuid.uuid4().hex}"
        staged = stage_root / "rejections.parquet"
        try:
            stage_root.mkdir(parents=True, exist_ok=False)
            _write_parquet(table, staged)
            restored = _verified_audit_table(staged)
            if restored.num_rows != table.num_rows:
                raise PartitionIntegrityError("staged_audit_row_count_mismatch")
            path.parent.mkdir(parents=True, exist_ok=True)
            (replace or os.replace)(staged, path)
        finally:
            if stage_root.exists():
                shutil.rmtree(stage_root)
        return AuditWriteResult(path, table.num_rows)


def read_audit_rejections(root: str | os.PathLike[str]) -> pa.Table:
    """Read the global audit only after its exact schema is verified."""
    root = Path(root)
    with _audit_lock(root):
        return _verified_audit_table(root / "audit" / "rejections.parquet")


# Concise alias for callers that already operate in the audit context.
append_rejections = append_audit_rejections


def _catalog_row(root: Path, verification: PartitionVerification) -> dict[str, Any]:
    manifest = verification.manifest
    if manifest is None:
        raise PartitionIntegrityError("verified_partition_manifest_missing")
    return {
        "competition": manifest["competition"],
        "kickoff_year": manifest["kickoff_year"],
        "match_id": manifest["match_id"],
        "game_id": manifest["game_id"],
        "root_slug": manifest["root_slug"],
        "title": manifest["title"],
        "kickoff_utc": _parse_manifest_utc(
            manifest["kickoff_utc"], field_name="kickoff_utc"
        ),
        "finished_utc": _parse_manifest_utc(
            manifest["finished_utc"], field_name="finished_utc"
        ),
        "relative_path": verification.path.relative_to(root).as_posix(),
        "accepted_market_count": manifest["accepted_market_count"],
        "rejected_market_count": manifest["rejected_market_count"],
        "price_count": manifest["files"]["prices.parquet"]["rows"],
        "trade_count": manifest["files"]["trades.parquet"]["rows"],
        "manifest_sha256": _sha256(verification.path / "manifest.json"),
    }


def rebuild_catalog(
    root: str | os.PathLike[str],
    *,
    replace: Callable[[str | os.PathLike[str], str | os.PathLike[str]], Any] | None = None,
) -> CatalogBuildResult:
    """Atomically rebuild the catalog from verified complete manifests only."""
    root = Path(root)
    rows: list[dict[str, Any]] = []
    issues: list[CatalogPartitionIssue] = []
    dataset = root / "dataset"
    candidates = (
        sorted(dataset.glob("competition=*/kickoff_year=*/match_id=*"))
        if dataset.is_dir()
        else []
    )
    for candidate in candidates:
        verification = verify_match_partition(candidate)
        if not verification.valid:
            issues.append(CatalogPartitionIssue(candidate, verification.issues))
            continue
        rows.append(_catalog_row(root, verification))
    rows.sort(
        key=lambda row: (
            row["kickoff_utc"],
            row["competition"],
            row["match_id"],
        )
    )
    table = table_from_rows("catalog", rows)
    path = root / "catalog" / "matches.parquet"
    stage_root = root / ".staging" / f"catalog-{uuid.uuid4().hex}"
    staged = stage_root / "matches.parquet"
    try:
        stage_root.mkdir(parents=True, exist_ok=False)
        _write_parquet(table, staged)
        restored = pq.ParquetFile(staged)
        try:
            if not restored.schema_arrow.equals(
                ALL_SCHEMAS["catalog"], check_metadata=True
            ):
                raise PartitionIntegrityError("staged_catalog_schema_mismatch")
            if restored.metadata.num_rows != table.num_rows:
                raise PartitionIntegrityError("staged_catalog_row_count_mismatch")
        finally:
            restored.close()
        path.parent.mkdir(parents=True, exist_ok=True)
        (replace or os.replace)(staged, path)
    finally:
        if stage_root.exists():
            shutil.rmtree(stage_root)
    return CatalogBuildResult(path, table.num_rows, tuple(issues))


def _read_catalog_file(path: Path) -> pa.Table:
    if not path.is_file():
        raise PartitionIntegrityError("catalog_file_missing")
    try:
        parquet_file = pq.ParquetFile(path)
        table = parquet_file.read()
    except (OSError, pa.ArrowException) as error:
        raise PartitionIntegrityError("catalog_file_unreadable") from error
    if not table.schema.equals(ALL_SCHEMAS["catalog"], check_metadata=True):
        raise PartitionIntegrityError("catalog_schema_mismatch")
    return table


@dataclass(frozen=True, slots=True, init=False)
class VerifiedPartitionReader:
    """Read multiple tables after one complete partition verification."""

    path: Path
    manifest: Mapping[str, Any]
    verification: PartitionVerification
    _checksums: tuple[tuple[str, str], ...]

    @classmethod
    def open(cls, partition: str | os.PathLike[str]) -> VerifiedPartitionReader:
        path = Path(partition).resolve()
        if any(part.casefold() == ".staging" for part in path.parts):
            raise PartitionIntegrityError("staging_partitions_are_not_readable")
        verification = verify_match_partition(path)
        if not verification.valid or verification.manifest is None:
            codes = ",".join(issue.code for issue in verification.issues)
            raise PartitionIntegrityError(f"partition_invalid:{codes}")
        files = verification.manifest.get("files")
        checksums: list[tuple[str, str]] = []
        for table_name in _PARQUET_TABLES:
            filename = f"{table_name}.parquet"
            metadata = files.get(filename) if isinstance(files, Mapping) else None
            sha256 = metadata.get("sha256") if isinstance(metadata, Mapping) else None
            if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
                raise PartitionIntegrityError(
                    f"partition_file_metadata_missing:{table_name}"
                )
            checksums.append((filename, sha256))
        reader = object.__new__(cls)
        object.__setattr__(reader, "path", path)
        object.__setattr__(reader, "manifest", verification.manifest)
        object.__setattr__(reader, "verification", verification)
        object.__setattr__(reader, "_checksums", tuple(checksums))
        return reader

    def read_table(self, table_name: str) -> pa.Table:
        if any(part.casefold() == ".staging" for part in self.path.parts):
            raise PartitionIntegrityError("staging_partitions_are_not_readable")
        if table_name not in _PARQUET_TABLES:
            raise ValueError(f"unknown_partition_table:{table_name}")
        filename = f"{table_name}.parquet"
        expected_sha = dict(self._checksums).get(filename)
        if expected_sha is None:
            raise PartitionIntegrityError(f"partition_file_metadata_missing:{table_name}")
        try:
            parquet_bytes = (self.path / filename).read_bytes()
        except OSError as error:
            raise PartitionIntegrityError(
                f"partition_table_unreadable:{table_name}"
            ) from error
        if hashlib.sha256(parquet_bytes).hexdigest() != expected_sha:
            raise PartitionIntegrityError(f"partition_checksum_mismatch:{table_name}")
        try:
            with (
                pa.BufferReader(parquet_bytes) as buffer,
                closing(pq.ParquetFile(buffer)) as parquet_file,
            ):
                table = parquet_file.read()
        except (OSError, pa.ArrowException) as error:
            raise PartitionIntegrityError(
                f"partition_table_unreadable:{table_name}"
            ) from error
        if not table.schema.equals(ALL_SCHEMAS[table_name], check_metadata=True):
            raise PartitionIntegrityError(f"partition_schema_mismatch:{table_name}")
        return table


def read_verified_table(
    partition: str | os.PathLike[str], table_name: str
) -> pa.Table:
    """Read one named table only from a complete checksum-valid formal partition."""
    path = Path(partition)
    if any(part.casefold() == ".staging" for part in path.parts):
        raise PartitionIntegrityError("staging_partitions_are_not_readable")
    if table_name not in _PARQUET_TABLES:
        raise ValueError(f"unknown_partition_table:{table_name}")
    return VerifiedPartitionReader.open(partition).read_table(table_name)


def _catalog_row_matches_manifest(row: Mapping[str, Any], manifest: Mapping[str, Any]) -> bool:
    return (
        row["competition"] == manifest["competition"]
        and row["kickoff_year"] == manifest["kickoff_year"]
        and row["match_id"] == manifest["match_id"]
        and row["game_id"] == manifest["game_id"]
        and row["root_slug"] == manifest["root_slug"]
        and row["title"] == manifest["title"]
        and row["kickoff_utc"]
        == _parse_manifest_utc(manifest["kickoff_utc"], field_name="kickoff_utc")
        and row["finished_utc"]
        == _parse_manifest_utc(manifest["finished_utc"], field_name="finished_utc")
        and row["accepted_market_count"] == manifest["accepted_market_count"]
        and row["rejected_market_count"] == manifest["rejected_market_count"]
        and row["price_count"] == manifest["files"]["prices.parquet"]["rows"]
        and row["trade_count"] == manifest["files"]["trades.parquet"]["rows"]
    )


def read_verified_catalog(root: str | os.PathLike[str]) -> pa.Table:
    """Read a catalog only when every referenced partition remains verified."""
    root = Path(root)
    table = _read_catalog_file(root / "catalog" / "matches.parquet")
    for row in table.to_pylist():
        expected = partition_path(
            root, row["competition"], row["kickoff_year"], row["match_id"]
        )
        if row["relative_path"] != expected.relative_to(root).as_posix():
            raise PartitionIntegrityError("catalog_partition_path_mismatch")
        verification = verify_match_partition(expected)
        if not verification.valid or verification.manifest is None:
            raise PartitionIntegrityError("catalog_partition_invalid")
        if row["manifest_sha256"] != _sha256(expected / "manifest.json"):
            raise PartitionIntegrityError("catalog_manifest_checksum_mismatch")
        if not _catalog_row_matches_manifest(row, verification.manifest):
            raise PartitionIntegrityError("catalog_manifest_mismatch")
    return table


list_verified_catalog = read_verified_catalog


@dataclass(frozen=True, slots=True)
class ArchiveReader:
    """Checksum-enforcing local reader with no network or stale-data fallback."""

    root: Path

    def __init__(self, root: str | os.PathLike[str]) -> None:
        object.__setattr__(self, "root", Path(root))

    def list_catalog(self) -> pa.Table:
        return read_verified_catalog(self.root)

    def read_table(
        self, competition: str, kickoff_year: int, match_id: str, table_name: str
    ) -> pa.Table:
        return read_verified_table(
            partition_path(
                self.root, competition, kickoff_year, match_id
            ),
            table_name,
        )


def read_partition_table(
    root: str | os.PathLike[str],
    competition: str,
    kickoff_year: int,
    match_id: str,
    table_name: str,
) -> pa.Table:
    return ArchiveReader(root).read_table(
        competition, kickoff_year, match_id, table_name
    )


__all__ = [
    "ArchiveReader",
    "AuditWriteResult",
    "CatalogBuildResult",
    "CatalogPartitionIssue",
    "MatchPartitionData",
    "PartitionIntegrityError",
    "PartitionVerification",
    "PartitionWriteResult",
    "RejectionRecord",
    "VerifiedPartitionReader",
    "VerificationIssue",
    "append_audit_rejections",
    "append_rejections",
    "list_verified_catalog",
    "partition_path",
    "read_audit_rejections",
    "read_partition_table",
    "read_verified_catalog",
    "read_verified_table",
    "rebuild_catalog",
    "verify_match_partition",
    "write_match_partition",
]
