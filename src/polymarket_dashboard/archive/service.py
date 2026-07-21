"""Collect and replay complete, quality-filtered match archives."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Protocol

from ..history import HISTORY_SOURCE, HistoryFetchResult, HistoryQuality
from ..models import EventGroup, MarketInfo, PricePoint, ResolvedMatch, TradePoint
from ..trades import TradeFetchResult, TradeQuality
from .price_quality import (
    NEUTRAL_PRICES,
    PriceHistoryAssessment,
    assess_price_history,
    build_price_window,
)
from .storage import (
    MatchPartitionData,
    PartitionIntegrityError,
    RejectionRecord,
    append_audit_rejections,
    partition_path,
    read_audit_rejections,
    read_verified_catalog,
    read_verified_table,
    rebuild_catalog,
    verify_match_partition,
    write_match_partition,
)

DEFAULT_ARCHIVE_ROOT = Path("D:/poly_data")
_ROOT_LOCKS_GUARD = threading.Lock()
_ROOT_LOCKS: dict[str, threading.Lock] = {}
_PARTITION_LOCKS_GUARD = threading.Lock()
_PARTITION_LOCKS: dict[str, threading.Lock] = {}


def _archive_root_key(root: Path) -> str:
    return os.path.normcase(os.path.normpath(str(root.resolve())))


def _root_lock(root: Path) -> threading.Lock:
    key = _archive_root_key(root)
    with _ROOT_LOCKS_GUARD:
        return _ROOT_LOCKS.setdefault(key, threading.Lock())


def _partition_lock(
    root: Path, competition_id: str, kickoff_year: int, match_id: str
) -> threading.Lock:
    key = _archive_root_key(
        partition_path(root, competition_id, kickoff_year, match_id)
    )
    with _PARTITION_LOCKS_GUARD:
        return _PARTITION_LOCKS.setdefault(key, threading.Lock())


class ArchivePriceClient(Protocol):
    def get_batch_price_history(
        self,
        token_ids: list[str],
        *,
        start_ts: int,
        end_ts: int,
        fidelity: int,
    ) -> dict[str, list[dict[str, Any]]]: ...


class ArchiveTradeClient(Protocol):
    def get_market_trades(
        self,
        condition_id: str,
        *,
        start_ts: int,
        end_ts: int,
    ) -> list[dict[str, Any]]: ...


class ArchiveCollectionError(RuntimeError):
    """Raised when a complete official partition cannot be collected or installed."""


@dataclass(frozen=True, slots=True)
class ArchiveExclusion:
    event_id: str | None
    market_id: str | None
    token_id: str | None
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ArchivedMatchBundle:
    match: ResolvedMatch
    groups: tuple[EventGroup, ...]
    history: HistoryFetchResult
    trades: TradeFetchResult


@dataclass(frozen=True, slots=True)
class ArchiveLoadResult:
    bundle: ArchivedMatchBundle
    source: Literal["archive", "official_api"]
    path: Path
    exclusions: tuple[ArchiveExclusion, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _TokenRef:
    event_id: str
    event_title: str
    market: MarketInfo
    outcome_index: int


@dataclass(frozen=True, slots=True)
class _RejectedCollection:
    exclusions: tuple[ArchiveExclusion, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class _CollectedArchive:
    bundle: ArchivedMatchBundle
    data: MatchPartitionData
    exclusions: tuple[ArchiveExclusion, ...]
    rejections: tuple[RejectionRecord, ...]


def _chunks(values: Sequence[str], size: int = 20):
    for offset in range(0, len(values), size):
        yield list(values[offset : offset + size])


def _decimal(value: Any, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ArchiveCollectionError(f"invalid {field_name}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ArchiveCollectionError(f"invalid {field_name}") from error
    if not result.is_finite():
        raise ArchiveCollectionError(f"invalid {field_name}")
    return result


def _utc(value: datetime | None, *, field_name: str) -> datetime:
    if value is None or value.tzinfo is None or value.utcoffset() is None:
        raise ArchiveCollectionError(f"missing {field_name}")
    return value.astimezone(UTC)


def _finished_time(
    match: ResolvedMatch, groups: Sequence[EventGroup]
) -> tuple[datetime, str] | None:
    root = match.root_event
    if not (root.ended or root.closed):
        return None
    if root.finished_time is not None:
        return _utc(root.finished_time, field_name="finishedTimestamp"), "finishedTimestamp"
    kickoff = _utc(root.start_time, field_name="kickoff")
    candidates = [
        value
        for group in groups
        for value in (
            group.finished_time,
            *(market.closed_time for market in group.markets),
        )
        if value is not None
    ]
    if not candidates:
        return None
    inferred = max(_utc(value, field_name="closedTime") for value in candidates)
    return min(inferred, kickoff + timedelta(hours=3)), "market_closedTime"


def _filter_groups(
    groups: Sequence[EventGroup], accepted_indexes: Mapping[str, tuple[int, ...]]
) -> tuple[EventGroup, ...]:
    filtered_groups: list[EventGroup] = []
    for group in groups:
        filtered_markets: list[MarketInfo] = []
        for market in group.markets:
            indexes = accepted_indexes.get(market.id, ())
            if not indexes:
                continue
            filtered_markets.append(
                replace(
                    market,
                    outcomes=tuple(market.outcomes[index] for index in indexes),
                    token_ids=tuple(market.token_ids[index] for index in indexes),
                    outcome_prices=tuple(
                        market.outcome_prices[index]
                        if index < len(market.outcome_prices)
                        else ""
                        for index in indexes
                    ),
                    unavailable_reason=None,
                )
            )
        if filtered_markets:
            filtered_groups.append(replace(group, markets=tuple(filtered_markets)))
    return tuple(filtered_groups)


def _trade_key(row: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        {key: row.get(key) for key in sorted(row)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _official_bundle(
    match: ResolvedMatch,
    groups: tuple[EventGroup, ...],
    refs: Mapping[str, _TokenRef],
    assessments: Mapping[str, PriceHistoryAssessment],
    accepted_tokens: set[str],
    trade_rows: tuple[dict[str, Any], ...],
    *,
    finished: datetime,
    observed: datetime,
) -> ArchivedMatchBundle:
    bundle_groups = list(groups)
    root_index = next(
        (
            index
            for index, group in enumerate(bundle_groups)
            if group.id == match.root_event.id
        ),
        None,
    )
    root = (
        bundle_groups[root_index]
        if root_index is not None
        else replace(match.root_event, markets=())
    )
    root = replace(root, finished_time=finished, closed=True)
    if root_index is not None:
        bundle_groups[root_index] = root

    history = HistoryFetchResult(
        histories={
            token_id: tuple(
                PricePoint(point.timestamp_utc, float(point.price))
                for point in assessments[token_id].points
            )
            for token_id in sorted(accepted_tokens)
        },
        failures={},
        quality={
            token_id: HistoryQuality(
                source=HISTORY_SOURCE,
                fetched_at_utc=observed,
                raw_points=assessments[token_id].raw_count,
                accepted_points=assessments[token_id].accepted_count,
                rejected_neutral_points=assessments[
                    token_id
                ].neutral_rejected_count,
                expected_minutes=assessments[token_id].expected_minutes,
                missing_minutes=(
                    assessments[token_id].expected_minutes
                    - assessments[token_id].accepted_count
                ),
            )
            for token_id in sorted(accepted_tokens)
        },
    )

    rows_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows_by_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in trade_rows:
        rows_by_market[row["market_id"]].append(row)
        rows_by_token[row["token_id"]].append(row)
    trade_points: dict[str, tuple[TradePoint, ...]] = {}
    trade_quality: dict[str, TradeQuality] = {}
    for token_id in sorted(accepted_tokens):
        market_id = refs[token_id].market.id
        selected = rows_by_token.get(token_id, [])
        buys = [row for row in selected if row["side"] == "BUY"]
        accepted_buys = [row for row in buys if row["price"] not in NEUTRAL_PRICES]
        trade_points[token_id] = tuple(
            TradePoint(
                timestamp_utc=row["timestamp_utc"],
                price=float(row["price"]),
                side="BUY",
                size=float(row["size"]),
                transaction_hash=row["transaction_hash"],
            )
            for row in sorted(accepted_buys, key=lambda value: value["timestamp_utc"])
        )
        market_rows = rows_by_market.get(market_id, [])
        trade_quality[token_id] = TradeQuality(
            raw_market_rows=len(market_rows),
            selected_token_rows=len(selected),
            accepted_buy_rows=len(accepted_buys),
            ignored_sell_rows=sum(row["side"] == "SELL" for row in selected),
            ignored_other_token_rows=len(market_rows) - len(selected),
            rejected_neutral_rows=len(buys) - len(accepted_buys),
        )
    trades = TradeFetchResult(
        trades=trade_points,
        failures={},
        quality=trade_quality,
    )
    return ArchivedMatchBundle(
        ResolvedMatch(root, match.game_id),
        tuple(bundle_groups),
        history,
        trades,
    )


class MatchArchiveService:
    """Cache-aside service for complete terminal match data."""

    def __init__(
        self,
        price_client: ArchivePriceClient,
        trade_client: ArchiveTradeClient,
        *,
        root: str | Path = DEFAULT_ARCHIVE_ROOT,
    ) -> None:
        self.price_client = price_client
        self.trade_client = trade_client
        self.root = Path(root)

    def _lock(self, key: tuple[str, int, str]) -> threading.Lock:
        return _partition_lock(self.root, *key)

    def _retire_formal_partition(self, target: Path) -> None:
        retired_root = self.root / ".staging" / f"retired-{uuid.uuid4().hex}"
        retired = retired_root / target.name
        with _root_lock(self.root):
            moved = False
            try:
                if target.exists():
                    retired_root.mkdir(parents=True, exist_ok=False)
                    os.replace(target, retired)
                    moved = True
                rebuild_catalog(self.root)
            except BaseException as error:
                restored = False
                try:
                    if moved:
                        os.replace(retired, target)
                        restored = True
                        rebuild_catalog(self.root)
                except BaseException as restore_error:
                    if restored:
                        catalog_tracks_target = False
                        try:
                            relative_target = target.relative_to(self.root).as_posix()
                            catalog_tracks_target = any(
                                row["relative_path"] == relative_target
                                for row in read_verified_catalog(self.root).to_pylist()
                            )
                        except PartitionIntegrityError:
                            pass
                        if not catalog_tracks_target:
                            (self.root / "catalog" / "matches.parquet").unlink(
                                missing_ok=True
                            )
                        if retired_root.exists():
                            shutil.rmtree(retired_root)
                    raise restore_error from error
                if retired_root.exists():
                    shutil.rmtree(retired_root)
                raise
            if retired_root.exists():
                shutil.rmtree(retired_root)

    def load_or_collect(
        self,
        competition_id: str,
        match: ResolvedMatch,
        groups: Sequence[EventGroup],
        *,
        now: datetime,
        refresh: bool = False,
    ) -> ArchiveLoadResult | None:
        """Return a terminal archive, atomically collecting a miss or explicit refresh."""
        finished = _finished_time(match, groups)
        if finished is None:
            return None
        kickoff = _utc(match.root_event.start_time, field_name="kickoff")
        match_id = match.root_event.id
        key = (competition_id, kickoff.year, match_id)
        target = partition_path(self.root, *key)
        warnings: list[str] = []
        with self._lock(key):
            if target.exists():
                verification = verify_match_partition(target)
                if verification.valid and not refresh:
                    return self._read(target, source="archive")
                if not verification.valid:
                    warnings.append(
                        "invalid local archive: "
                        + ",".join(issue.code for issue in verification.issues)
                    )
            try:
                collected = self._collect(
                    competition_id,
                    match,
                    tuple(groups),
                    kickoff=kickoff,
                    finished=finished[0],
                    finished_source=finished[1],
                    observed=_utc(now, field_name="now"),
                )
            except ArchiveCollectionError:
                raise
            except Exception as error:  # noqa: BLE001 - preserve the visible root cause
                raise ArchiveCollectionError(str(error) or error.__class__.__name__) from error
            if isinstance(collected, _RejectedCollection):
                try:
                    self._retire_formal_partition(target)
                except Exception as error:  # noqa: BLE001 - visible retirement failure
                    raise ArchiveCollectionError(
                        "local archive retirement failed: "
                        + (str(error) or error.__class__.__name__)
                    ) from error
                rejected_root = replace(match.root_event, finished_time=finished[0])
                return ArchiveLoadResult(
                    bundle=ArchivedMatchBundle(
                        ResolvedMatch(rejected_root, match.game_id),
                        (),
                        HistoryFetchResult(histories={}, failures={}),
                        TradeFetchResult(trades={}, failures={}),
                    ),
                    source="official_api",
                    path=target,
                    exclusions=collected.exclusions,
                    warnings=tuple((*warnings, collected.reason)),
                )
            try:
                append_audit_rejections(self.root, collected.rejections)
                with _root_lock(self.root):
                    write_match_partition(
                        self.root,
                        collected.data,
                        refresh=target.exists(),
                    )
                    rebuild_catalog(self.root)
                result = self._read(target, source="official_api")
            except Exception as error:  # noqa: BLE001 - visible write failure
                warning = "local archive write failed: " + (
                    str(error) or error.__class__.__name__
                )
                return ArchiveLoadResult(
                    bundle=collected.bundle,
                    source="official_api",
                    path=target,
                    exclusions=collected.exclusions,
                    warnings=tuple((*warnings, warning)),
                )
            return replace(result, warnings=tuple(warnings))

    def load_complete(
        self, competition_id: str, kickoff_year: int, match_id: str
    ) -> ArchiveLoadResult | None:
        """Read one checksum-valid complete partition without any API fallback."""
        key = (competition_id, kickoff_year, match_id)
        with self._lock(key):
            target = partition_path(self.root, *key)
            if not target.exists():
                return None
            verification = verify_match_partition(target)
            if not verification.valid:
                return None
            return self._read(target, source="archive")

    def find_complete(
        self,
        kind: Literal["numeric", "slug"],
        value: str,
    ) -> ArchiveLoadResult | None:
        """Find one unambiguous verified archive by Event ID, gameId, or slug."""
        if kind not in {"numeric", "slug"}:
            raise ValueError(f"unsupported archive reference kind: {kind}")
        with _root_lock(self.root):
            try:
                catalog = read_verified_catalog(self.root)
            except PartitionIntegrityError:
                rebuild_catalog(self.root)
                catalog = read_verified_catalog(self.root)
            rows = catalog.to_pylist()
            if kind == "slug":
                matches = [row for row in rows if row["root_slug"] == value]
            else:
                matches = [
                    row
                    for row in rows
                    if row["match_id"] == value or row["game_id"] == value
                ]
            identities = {
                (row["competition"], row["kickoff_year"], row["match_id"])
                for row in matches
            }
        if len(identities) != 1:
            return None
        competition_id, kickoff_year, match_id = identities.pop()
        return self.load_complete(competition_id, kickoff_year, match_id)

    def _token_refs(self, groups: Sequence[EventGroup]) -> dict[str, _TokenRef]:
        refs: dict[str, _TokenRef] = {}
        for group in groups:
            for market in group.markets:
                for outcome_index in market.available_outcome_indexes:
                    token_id = market.token_ids[outcome_index]
                    if token_id in refs:
                        raise ArchiveCollectionError(f"duplicate official token: {token_id}")
                    refs[token_id] = _TokenRef(
                        event_id=group.id,
                        event_title=group.title,
                        market=market,
                        outcome_index=outcome_index,
                    )
        return refs

    def _assess_histories(
        self,
        refs: Mapping[str, _TokenRef],
        *,
        start_ts: int,
        end_ts: int,
        kickoff: datetime,
        finished: datetime,
    ) -> dict[str, PriceHistoryAssessment]:
        window = build_price_window(kickoff=kickoff, finished=finished)
        assessments: dict[str, PriceHistoryAssessment] = {}
        token_ids = tuple(refs)
        for batch in _chunks(token_ids):
            try:
                returned = self.price_client.get_batch_price_history(
                    batch, start_ts=start_ts, end_ts=end_ts, fidelity=1
                )
            except Exception as error:  # noqa: BLE001 - API error must remain visible
                raise ArchiveCollectionError(str(error) or error.__class__.__name__) from error
            if not isinstance(returned, dict):
                raise ArchiveCollectionError("CLOB history response is not a token mapping")
            unknown = set(returned) - set(batch)
            if unknown:
                raise ArchiveCollectionError(
                    "CLOB history returned unknown tokens: " + ",".join(sorted(unknown))
                )
            for token_id in batch:
                raw_points = returned.get(token_id, [])
                if not isinstance(raw_points, list):
                    raise ArchiveCollectionError(f"invalid CLOB history for {token_id}")
                try:
                    assessments[token_id] = assess_price_history(
                        raw_points, window=window
                    )
                except ValueError as error:
                    raise ArchiveCollectionError(
                        f"invalid CLOB history for {token_id}: {error}"
                    ) from error
        return assessments

    def _collect_trades(
        self,
        refs: Mapping[str, _TokenRef],
        accepted_tokens: set[str],
        *,
        match_id: str,
        start_ts: int,
        end_ts: int,
    ) -> tuple[dict[str, Any], ...]:
        accepted_by_market: dict[str, set[str]] = defaultdict(set)
        ref_by_market: dict[str, _TokenRef] = {}
        for token_id in accepted_tokens:
            ref = refs[token_id]
            accepted_by_market[ref.market.id].add(token_id)
            ref_by_market[ref.market.id] = ref
        rows_by_key: dict[str, dict[str, Any]] = {}
        for market_id in sorted(accepted_by_market):
            ref = ref_by_market[market_id]
            if not ref.market.condition_id:
                raise ArchiveCollectionError(f"missing conditionId for {market_id}")
            try:
                raw_rows = self.trade_client.get_market_trades(
                    ref.market.condition_id, start_ts=start_ts, end_ts=end_ts
                )
            except Exception as error:  # noqa: BLE001 - API error must remain visible
                raise ArchiveCollectionError(str(error) or error.__class__.__name__) from error
            if not isinstance(raw_rows, list):
                raise ArchiveCollectionError(f"invalid trade response for {market_id}")
            accepted_market_tokens = accepted_by_market[market_id]
            for raw in raw_rows:
                if not isinstance(raw, Mapping):
                    raise ArchiveCollectionError(f"invalid trade row for {market_id}")
                token_id = str(raw.get("asset") or "")
                if token_id not in accepted_market_tokens:
                    continue
                try:
                    timestamp = int(raw["timestamp"])
                except (KeyError, TypeError, ValueError, OverflowError) as error:
                    raise ArchiveCollectionError(
                        f"invalid trade timestamp for {token_id}"
                    ) from error
                if timestamp < start_ts or timestamp > end_ts:
                    continue
                price = _decimal(raw.get("price"), field_name="trade price")
                size = _decimal(raw.get("size", 0), field_name="trade size")
                side = str(raw.get("side") or "").upper()
                if not Decimal(0) <= price <= Decimal(1) or size < 0:
                    raise ArchiveCollectionError(f"invalid trade values for {token_id}")
                if side not in {"BUY", "SELL"}:
                    raise ArchiveCollectionError(f"invalid trade side for {token_id}")
                token_ref = refs[token_id]
                key = _trade_key(raw)
                rows_by_key[key] = {
                    "match_id": match_id,
                    "market_id": market_id,
                    "token_id": token_id,
                    "trade_id": key,
                    "transaction_hash": str(raw.get("transactionHash") or ""),
                    "timestamp_utc": datetime.fromtimestamp(timestamp, tz=UTC),
                    "side": side,
                    "outcome_label": token_ref.market.outcomes[
                        token_ref.outcome_index
                    ],
                    "price": price,
                    "size": size,
                    "source": "data_api",
                }
        return tuple(rows_by_key[key] for key in sorted(rows_by_key))

    def _collect(
        self,
        competition_id: str,
        match: ResolvedMatch,
        groups: tuple[EventGroup, ...],
        *,
        kickoff: datetime,
        finished: datetime,
        finished_source: str,
        observed: datetime,
    ) -> _CollectedArchive | _RejectedCollection:
        match_id = match.root_event.id
        window = build_price_window(kickoff=kickoff, finished=finished)
        start_ts = int(window.start_utc.timestamp())
        end_ts = int(finished.timestamp())
        exclusions: list[ArchiveExclusion] = []
        rejections: list[RejectionRecord] = []
        for group in groups:
            for market in group.markets:
                reason_code = None
                if not market.token_ids or len(market.outcomes) != len(
                    market.token_ids
                ):
                    reason_code = "invalid_outcome_token_mapping"
                elif not market.order_book_enabled:
                    reason_code = "order_book_unavailable"
                if reason_code is None:
                    continue
                tokens: tuple[str | None, ...] = market.token_ids or (None,)
                for token_id in tokens:
                    exclusions.append(
                        ArchiveExclusion(
                            group.id,
                            market.id,
                            token_id,
                            (reason_code,),
                        )
                    )
                    rejections.append(
                        RejectionRecord(
                            competition=competition_id,
                            match_id=match_id,
                            event_id=group.id,
                            market_id=market.id,
                            token_id=token_id,
                            scope="token" if token_id is not None else "market",
                            reason_code=reason_code,
                            raw_count=None,
                            accepted_count=None,
                            rejected_count=None,
                            expected_minutes=window.expected_minutes,
                            coverage=None,
                            max_gap_minutes=None,
                            entry_present=None,
                            anomaly_count=None,
                            observed_utc=observed,
                        )
                    )
        refs = self._token_refs(groups)
        if not refs:
            append_audit_rejections(self.root, rejections)
            return _RejectedCollection(
                tuple(exclusions),
                "match has no official outcome tokens",
            )
        assessments = self._assess_histories(
            refs,
            start_ts=start_ts,
            end_ts=end_ts,
            kickoff=kickoff,
            finished=finished,
        )
        accepted_tokens = {
            token_id for token_id, assessment in assessments.items() if assessment.accepted
        }
        for token_id, assessment in assessments.items():
            if token_id in accepted_tokens:
                continue
            ref = refs[token_id]
            reason_codes = tuple(reason.code for reason in assessment.reasons)
            exclusions.append(
                ArchiveExclusion(
                    ref.event_id, ref.market.id, token_id, reason_codes
                )
            )
            for reason_code in reason_codes:
                rejections.append(
                    RejectionRecord(
                        competition=competition_id,
                        match_id=match_id,
                        event_id=ref.event_id,
                        market_id=ref.market.id,
                        token_id=token_id,
                        scope="token",
                        reason_code=reason_code,
                        raw_count=assessment.raw_count,
                        accepted_count=assessment.accepted_count,
                        rejected_count=assessment.neutral_rejected_count,
                        expected_minutes=assessment.expected_minutes,
                        coverage=assessment.coverage_ratio,
                        max_gap_minutes=assessment.max_consecutive_missing_minutes,
                        entry_present=assessment.entry_present,
                        anomaly_count=assessment.isolated_anomaly_count,
                        observed_utc=observed,
                    )
                )

        if not accepted_tokens:
            append_audit_rejections(self.root, rejections)
            return _RejectedCollection(
                tuple(exclusions),
                "no quality-approved outcome tokens",
            )
        accepted_indexes: dict[str, tuple[int, ...]] = {}
        for token_id in accepted_tokens:
            ref = refs[token_id]
            accepted_indexes.setdefault(ref.market.id, ())
            accepted_indexes[ref.market.id] = tuple(
                sorted((*accepted_indexes[ref.market.id], ref.outcome_index))
            )
        accepted_groups = _filter_groups(groups, accepted_indexes)
        accepted_markets = {
            market.id: (group, market)
            for group in accepted_groups
            for market in group.markets
        }

        events = tuple(
            {
                "match_id": match_id,
                "event_id": group.id,
                "title": group.title,
                "slug": group.slug,
                "game_id": group.game_id,
                "series_slug": group.series_slug,
                "series_ids": json.dumps(group.series_ids, separators=(",", ":")),
                "start_time": group.start_time,
                "finished_time": group.finished_time,
                "closed": group.closed,
                "ended": group.ended,
                "score": group.score,
                "volume": Decimal(str(group.volume)),
                "is_root": group.id == match.root_event.id,
            }
            for group in groups
        )
        market_rows = tuple(
            {
                "match_id": match_id,
                "event_id": group.id,
                "market_id": market.id,
                "condition_id": market.condition_id,
                "question": market.question,
                "label": market.label,
                "slug": None,
                "family": market.market_type,
                "market_type": market.market_type,
                "line": market.line,
                "tick_size": market.min_tick_size,
                "volume": market.volume,
                "order_book_enabled": market.order_book_enabled,
                "closed": market.closed,
                "closed_time": market.closed_time,
                "accepted": True,
            }
            for group, market in accepted_markets.values()
        )
        outcome_rows: list[dict[str, Any]] = []
        for token_id in sorted(accepted_tokens):
            ref = refs[token_id]
            outcome_rows.append(
                {
                    "match_id": match_id,
                    "market_id": ref.market.id,
                    "outcome_index": ref.outcome_index,
                    "outcome_label": ref.market.outcomes[ref.outcome_index],
                    "token_id": token_id,
                    "outcome_price": (
                        ref.market.outcome_prices[ref.outcome_index]
                        if ref.outcome_index < len(ref.market.outcome_prices)
                        and ref.market.outcome_prices[ref.outcome_index] != ""
                        else None
                    ),
                    "selected": True,
                }
            )
        price_rows = tuple(
            {
                "match_id": match_id,
                "market_id": refs[token_id].market.id,
                "token_id": token_id,
                "timestamp_utc": point.timestamp_utc,
                "price": point.price,
                "source": "clob_prices_history",
            }
            for token_id in sorted(accepted_tokens)
            for point in assessments[token_id].points
        )
        quality_rows = tuple(
            {
                "match_id": match_id,
                "market_id": refs[token_id].market.id,
                "token_id": token_id,
                "raw_count": assessment.raw_count,
                "accepted_count": assessment.accepted_count,
                "neutral_rejected_count": assessment.neutral_rejected_count,
                "expected_minutes": assessment.expected_minutes,
                "missing_minutes": assessment.expected_minutes
                - assessment.accepted_count,
                "coverage": assessment.coverage_ratio,
                "max_gap_minutes": assessment.max_consecutive_missing_minutes,
                "entry_present": assessment.entry_present,
                "anomaly_count": assessment.isolated_anomaly_count,
            }
            for token_id in sorted(accepted_tokens)
            for assessment in (assessments[token_id],)
        )
        trade_rows = self._collect_trades(
            refs,
            accepted_tokens,
            match_id=match_id,
            start_ts=start_ts,
            end_ts=end_ts,
        )
        bundle = _official_bundle(
            match,
            accepted_groups,
            refs,
            assessments,
            accepted_tokens,
            trade_rows,
            finished=finished,
            observed=observed,
        )
        root = match.root_event
        data = MatchPartitionData(
            competition=competition_id,
            match_id=match_id,
            kickoff_utc=kickoff,
            finished_utc=finished,
            window_start_utc=window.start_utc,
            window_end_utc=window.end_utc,
            match={
                "competition": competition_id,
                "match_id": match_id,
                "game_id": match.game_id,
                "root_event_id": root.id,
                "root_slug": root.slug,
                "title": root.title,
                "kickoff_utc": kickoff,
                "finished_utc": finished,
                "window_start_utc": window.start_utc,
                "window_end_utc": window.end_utc,
                "closed": root.closed or root.ended,
                "ended": root.ended,
                "score": root.score,
                "volume": Decimal(str(root.volume)),
                "finished_source": finished_source,
                "generated_utc": observed,
            },
            events=events,
            markets=market_rows,
            outcomes=tuple(outcome_rows),
            prices=price_rows,
            price_quality=quality_rows,
            trades=trade_rows,
            rejections=tuple(rejections),
        )
        return _CollectedArchive(
            bundle=bundle,
            data=data,
            exclusions=tuple(exclusions),
            rejections=tuple(rejections),
        )

    def _read_exclusions(self, match_id: str) -> tuple[ArchiveExclusion, ...]:
        try:
            rows = read_audit_rejections(self.root).to_pylist()
        except PartitionIntegrityError as error:
            if str(error) == "audit_file_missing":
                return ()
            raise
        grouped: dict[tuple[str | None, str | None, str | None], set[str]] = defaultdict(set)
        for row in rows:
            if row["match_id"] != match_id:
                continue
            key = (row["event_id"], row["market_id"], row["token_id"])
            grouped[key].add(row["reason_code"])
        return tuple(
            ArchiveExclusion(*key, tuple(sorted(grouped[key])))
            for key in sorted(grouped, key=lambda value: tuple(item or "" for item in value))
        )

    def _read(
        self, path: Path, *, source: Literal["archive", "official_api"]
    ) -> ArchiveLoadResult:
        match_row = read_verified_table(path, "match").to_pylist()[0]
        event_rows = read_verified_table(path, "events").to_pylist()
        market_rows = read_verified_table(path, "markets").to_pylist()
        outcome_rows = read_verified_table(path, "outcomes").to_pylist()
        price_rows = read_verified_table(path, "prices").to_pylist()
        quality_rows = read_verified_table(path, "price_quality").to_pylist()
        trade_rows = read_verified_table(path, "trades").to_pylist()

        outcomes_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in outcome_rows:
            outcomes_by_market[row["market_id"]].append(row)
        markets_by_event: dict[str, list[MarketInfo]] = defaultdict(list)
        for row in market_rows:
            outcomes = sorted(
                outcomes_by_market[row["market_id"]],
                key=lambda value: value["outcome_index"],
            )
            market = MarketInfo(
                id=row["market_id"],
                condition_id=row["condition_id"],
                question=row["question"] or row["market_id"],
                label=row["label"] or row["question"] or row["market_id"],
                market_type=row["market_type"] or row["family"],
                line=float(row["line"]) if row["line"] is not None else None,
                outcomes=tuple(item["outcome_label"] for item in outcomes),
                token_ids=tuple(item["token_id"] for item in outcomes),
                outcome_prices=tuple(
                    str(item["outcome_price"])
                    if item["outcome_price"] is not None
                    else ""
                    for item in outcomes
                ),
                volume=float(row["volume"] or 0),
                closed=bool(row["closed"]),
                order_book_enabled=bool(row["order_book_enabled"]),
                start_time=None,
                closed_time=row["closed_time"],
                min_tick_size=(
                    float(row["tick_size"])
                    if row["tick_size"] is not None
                    else None
                ),
                unavailable_reason=None,
            )
            markets_by_event[str(row["event_id"])].append(market)

        events: list[EventGroup] = []
        for row in event_rows:
            try:
                series_ids = tuple(json.loads(row["series_ids"] or "[]"))
            except (TypeError, ValueError) as error:
                raise PartitionIntegrityError("event_series_ids_invalid") from error
            events.append(
                EventGroup(
                    id=row["event_id"],
                    title=row["title"],
                    slug=row["slug"] or "",
                    game_id=row["game_id"],
                    series_slug=row["series_slug"] or "",
                    series_ids=series_ids,
                    start_time=row["start_time"],
                    finished_time=row["finished_time"],
                    closed=bool(row["closed"]),
                    ended=bool(row["ended"]),
                    score=row["score"],
                    volume=float(row["volume"] or 0),
                    markets=tuple(markets_by_event.get(row["event_id"], ())),
                )
            )
        root_id = match_row["root_event_id"] or match_row["match_id"]
        root_index = next(
            (index for index, event in enumerate(events) if event.id == root_id),
            None,
        )
        root = events[root_index] if root_index is not None else None
        if root is None:
            raise PartitionIntegrityError("root_event_missing")
        root = replace(
            root,
            finished_time=match_row["finished_utc"],
            closed=bool(match_row["closed"]),
            ended=bool(match_row["ended"]),
            score=match_row["score"],
        )
        events[root_index] = root
        match = ResolvedMatch(root_event=root, game_id=match_row["game_id"] or "")

        history_points: dict[str, list[PricePoint]] = defaultdict(list)
        for row in price_rows:
            history_points[row["token_id"]].append(
                PricePoint(row["timestamp_utc"], float(row["price"]))
            )
        history_quality = {
            row["token_id"]: HistoryQuality(
                source=HISTORY_SOURCE,
                fetched_at_utc=match_row["generated_utc"],
                raw_points=row["raw_count"],
                accepted_points=row["accepted_count"],
                rejected_neutral_points=row["neutral_rejected_count"],
                expected_minutes=row["expected_minutes"],
                missing_minutes=row["missing_minutes"],
            )
            for row in quality_rows
        }
        history = HistoryFetchResult(
            histories={
                token_id: tuple(sorted(points, key=lambda point: point.timestamp_utc))
                for token_id, points in history_points.items()
            },
            failures={},
            quality=history_quality,
        )

        trades_by_market: dict[str, list[dict[str, Any]]] = defaultdict(list)
        trades_by_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in trade_rows:
            trades_by_market[row["market_id"]].append(row)
            trades_by_token[row["token_id"]].append(row)
        token_market = {
            outcome["token_id"]: outcome["market_id"] for outcome in outcome_rows
        }
        trade_points: dict[str, tuple[TradePoint, ...]] = {}
        trade_quality: dict[str, TradeQuality] = {}
        for token_id, market_id in token_market.items():
            selected = trades_by_token.get(token_id, [])
            buys = [row for row in selected if row["side"] == "BUY"]
            accepted_buys = [row for row in buys if row["price"] not in NEUTRAL_PRICES]
            trade_points[token_id] = tuple(
                TradePoint(
                    timestamp_utc=row["timestamp_utc"],
                    price=float(row["price"]),
                    side="BUY",
                    size=float(row["size"]),
                    transaction_hash=row["transaction_hash"] or "",
                )
                for row in sorted(accepted_buys, key=lambda value: value["timestamp_utc"])
            )
            market_trade_rows = trades_by_market.get(market_id, [])
            trade_quality[token_id] = TradeQuality(
                raw_market_rows=len(market_trade_rows),
                selected_token_rows=len(selected),
                accepted_buy_rows=len(accepted_buys),
                ignored_sell_rows=sum(row["side"] == "SELL" for row in selected),
                ignored_other_token_rows=len(market_trade_rows) - len(selected),
                rejected_neutral_rows=len(buys) - len(accepted_buys),
            )
        trades = TradeFetchResult(
            trades=trade_points, failures={}, quality=trade_quality
        )
        return ArchiveLoadResult(
            bundle=ArchivedMatchBundle(
                match,
                tuple(event for event in events if event.markets),
                history,
                trades,
            ),
            source=source,
            path=path,
            exclusions=self._read_exclusions(match_row["match_id"]),
        )


__all__ = [
    "DEFAULT_ARCHIVE_ROOT",
    "ArchiveCollectionError",
    "ArchiveExclusion",
    "ArchiveLoadResult",
    "ArchivedMatchBundle",
    "MatchArchiveService",
]
