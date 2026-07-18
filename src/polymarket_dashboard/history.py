"""Fetch and normalize one-minute CLOB price histories."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from .models import MarketSeries, PricePoint


class BatchHistoryClient(Protocol):
    def get_batch_price_history(
        self,
        token_ids: list[str],
        *,
        start_ts: int,
        end_ts: int,
        fidelity: int,
    ) -> dict[str, list[dict[str, Any]]]: ...


@dataclass(frozen=True, slots=True)
class HistoryQuality:
    source: str
    fetched_at_utc: datetime
    raw_points: int
    accepted_points: int
    rejected_neutral_points: int
    expected_minutes: int
    missing_minutes: int


@dataclass(frozen=True, slots=True)
class HistoryFetchResult:
    histories: dict[str, tuple[PricePoint, ...]]
    failures: dict[str, str]
    failed_batches: int = 0
    quality: dict[str, HistoryQuality] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _NormalizedHistory:
    points: tuple[PricePoint, ...]
    raw_points: int
    rejected_neutral_points: int
    expected_minutes: int


NEUTRAL_PRICES = frozenset(
    {Decimal("0.4995"), Decimal("0.5000"), Decimal("0.5005")}
)
HISTORY_SOURCE = "Polymarket CLOB /batch-prices-history"


def _chunks(values: list[str], size: int = 20):
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _normalize_history(
    raw_points: Any,
    *,
    start_ts: int,
    end_ts: int,
    token_end_ts: int,
) -> _NormalizedHistory:
    if not isinstance(raw_points, list):
        raise ValueError("价格历史必须是数组")

    per_minute: dict[int, tuple[int, Decimal]] = {}
    raw_count = 0
    rejected_neutral = 0
    for raw_point in raw_points:
        if not isinstance(raw_point, dict):
            raise ValueError("价格点必须是对象")
        if "t" not in raw_point or "p" not in raw_point:
            raise ValueError("价格点缺少 t 或 p")
        try:
            timestamp = int(raw_point["t"])
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("价格点 t 必须是整数时间戳") from error
        if isinstance(raw_point["t"], bool) or (
            isinstance(raw_point["t"], float) and raw_point["t"] != timestamp
        ):
            raise ValueError("价格点 t 必须是整数时间戳")
        try:
            probability = Decimal(str(raw_point["p"]))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValueError("价格 p 必须是数字") from error
        if not start_ts <= timestamp <= end_ts:
            raise ValueError("价格时间戳超出请求窗口")
        if not probability.is_finite() or not Decimal(0) <= probability <= Decimal(1):
            raise ValueError("价格必须是 [0, 1] 内的有限数")
        if timestamp <= token_end_ts:
            raw_count += 1
            if probability in NEUTRAL_PRICES:
                rejected_neutral += 1
            minute = timestamp // 60
            previous = per_minute.get(minute)
            if previous is None or timestamp >= previous[0]:
                per_minute[minute] = (timestamp, probability)

    points = tuple(
        PricePoint(
            timestamp_utc=datetime.fromtimestamp(timestamp, tz=UTC),
            probability=float(probability),
        )
        for timestamp, probability in sorted(per_minute.values())
        if probability not in NEUTRAL_PRICES
    )
    expected_minutes = max(0, token_end_ts // 60 - start_ts // 60 + 1)
    return _NormalizedHistory(
        points=points,
        raw_points=raw_count,
        rejected_neutral_points=rejected_neutral,
        expected_minutes=expected_minutes,
    )


def fetch_price_histories(
    series: list[MarketSeries],
    *,
    start_ts: int,
    end_ts: int,
    fidelity: int,
    client: BatchHistoryClient,
) -> HistoryFetchResult:
    """Fetch selected histories in stable batches of at most twenty tokens."""
    histories: dict[str, tuple[PricePoint, ...]] = {}
    failures: dict[str, str] = {}
    quality: dict[str, HistoryQuality] = {}
    failed_batches = 0
    fetched_at_utc = datetime.now(tz=UTC)
    series_by_token = {item.token_id: item for item in series}
    token_ids = list(series_by_token)
    for token_batch in _chunks(token_ids):
        try:
            raw_histories = client.get_batch_price_history(
                token_batch,
                start_ts=start_ts,
                end_ts=end_ts,
                fidelity=fidelity,
            )
        except Exception as error:  # noqa: BLE001 - preserve other successful batches
            failed_batches += 1
            message = str(error) or error.__class__.__name__
            failures.update(dict.fromkeys(token_batch, message))
            continue
        if not isinstance(raw_histories, dict):
            failed_batches += 1
            failures.update(
                dict.fromkeys(token_batch, "CLOB 返回的价格历史不是 token 映射")
            )
            continue
        unknown_tokens = set(raw_histories) - set(token_batch)
        if unknown_tokens:
            failed_batches += 1
            unknown = ", ".join(sorted(map(str, unknown_tokens)))
            failures.update(
                dict.fromkeys(token_batch, f"CLOB 返回未知 token：{unknown}")
            )
            continue
        for token_id in token_batch:
            item = series_by_token[token_id]
            token_end_ts = min(
                end_ts,
                (
                    int(item.closed_time.timestamp())
                    if item.closed_time is not None
                    else end_ts
                )
            )
            try:
                normalized = _normalize_history(
                    raw_histories.get(token_id, []),
                    start_ts=start_ts,
                    end_ts=end_ts,
                    token_end_ts=token_end_ts,
                )
                histories[token_id] = normalized.points
                quality[token_id] = HistoryQuality(
                    source=HISTORY_SOURCE,
                    fetched_at_utc=fetched_at_utc,
                    raw_points=normalized.raw_points,
                    accepted_points=len(normalized.points),
                    rejected_neutral_points=normalized.rejected_neutral_points,
                    expected_minutes=normalized.expected_minutes,
                    missing_minutes=max(
                        0, normalized.expected_minutes - len(normalized.points)
                    ),
                )
            except ValueError as error:
                failures[token_id] = str(error)
    return HistoryFetchResult(
        histories=histories,
        failures=failures,
        failed_batches=failed_batches,
        quality=quality,
    )
