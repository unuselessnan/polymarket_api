"""Normalize official price rows at UTC-minute granularity."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

NEUTRAL_PRICES = frozenset(
    {Decimal("0.4995"), Decimal("0.5000"), Decimal("0.5005")}
)
MIN_COVERAGE_RATIO = Decimal("0.80")


@dataclass(frozen=True, slots=True)
class PriceWindow:
    start_utc: datetime
    end_utc: datetime
    expected_minutes: int

    def __post_init__(self) -> None:
        for field_name, value in (
            ("start_utc", self.start_utc),
            ("end_utc", self.end_utc),
        ):
            if not isinstance(value, datetime):
                raise ValueError(f"{field_name}_must_be_datetime")
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field_name}_must_be_timezone_aware")
            if value.tzinfo is not UTC:
                raise ValueError(f"{field_name}_must_be_utc")
            if value.second or value.microsecond:
                raise ValueError(f"{field_name}_must_be_minute_aligned")
        if self.end_utc < self.start_utc:
            raise ValueError("end_precedes_start")
        if isinstance(self.expected_minutes, bool) or not isinstance(
            self.expected_minutes, int
        ):
            raise ValueError("expected_minutes_must_be_integer")
        if self.expected_minutes <= 0:
            raise ValueError("expected_minutes_must_be_positive")
        inclusive_minutes = int(
            (self.end_utc - self.start_utc).total_seconds() // 60
        ) + 1
        if self.expected_minutes != inclusive_minutes:
            raise ValueError("expected_minutes_must_match_inclusive_duration")


@dataclass(frozen=True, slots=True)
class NormalizedPricePoint:
    timestamp_utc: datetime
    price: Decimal


@dataclass(frozen=True, slots=True)
class PriceQualityReason:
    code: str
    expected: Decimal | int | bool | None = None
    actual: Decimal | int | bool | None = None


@dataclass(frozen=True, slots=True)
class PriceHistoryAssessment:
    points: tuple[NormalizedPricePoint, ...]
    raw_count: int
    superseded_count: int
    neutral_rejected_count: int
    expected_minutes: int
    coverage_ratio: Decimal
    max_consecutive_missing_minutes: int
    entry_present: bool
    isolated_anomaly_count: int
    reasons: tuple[PriceQualityReason, ...]

    @property
    def accepted_count(self) -> int:
        return len(self.points)

    @property
    def accepted(self) -> bool:
        return not self.reasons


def _utc_minute(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name}_must_be_timezone_aware")
    return value.astimezone(UTC).replace(second=0, microsecond=0)


def build_price_window(*, kickoff: datetime, finished: datetime) -> PriceWindow:
    start_utc = _utc_minute(kickoff, field_name="kickoff") - timedelta(minutes=30)
    end_utc = _utc_minute(finished, field_name="finished")
    if end_utc < start_utc:
        raise ValueError("finished_precedes_window_start")
    expected_minutes = int((end_utc - start_utc).total_seconds() // 60) + 1
    return PriceWindow(
        start_utc=start_utc,
        end_utc=end_utc,
        expected_minutes=expected_minutes,
    )


def _official_timestamp(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("invalid_official_timestamp")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("invalid_official_timestamp")
        return int(value)
    if isinstance(value, str):
        unsigned = value.removeprefix("-")
        if value != value.strip() or not unsigned.isdigit():
            raise ValueError("invalid_official_timestamp")
        return int(value)
    raise ValueError("invalid_official_timestamp")


def _official_price(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("invalid_official_price")
    if isinstance(value, str) and (not value or value != value.strip()):
        raise ValueError("invalid_official_price")
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError("invalid_official_price") from error
    if not price.is_finite() or not Decimal(0) <= price <= Decimal(1):
        raise ValueError("invalid_official_price")
    return price


def _is_isolated_boundary_anomaly(
    left: NormalizedPricePoint,
    point: NormalizedPricePoint,
    right: NormalizedPricePoint,
) -> bool:
    point_minute = int(point.timestamp_utc.timestamp()) // 60
    left_minute = int(left.timestamp_utc.timestamp()) // 60
    right_minute = int(right.timestamp_utc.timestamp()) // 60
    if point_minute - left_minute > 2 or right_minute - point_minute > 2:
        return False
    if abs(left.price - right.price) > Decimal("0.02"):
        return False
    if point.price == 0:
        return left.price >= Decimal("0.95") and right.price >= Decimal("0.95")
    if point.price == 1:
        return left.price <= Decimal("0.05") and right.price <= Decimal("0.05")
    return False


def assess_price_history(
    raw_points: Iterable[Mapping[str, Any]], *, window: PriceWindow
) -> PriceHistoryAssessment:
    start_minute = int(window.start_utc.timestamp()) // 60
    end_minute = int(window.end_utc.timestamp()) // 60
    per_minute: dict[int, tuple[int, Decimal]] = {}
    raw_count = 0
    superseded_count = 0
    for raw_point in raw_points:
        if "t" not in raw_point or "p" not in raw_point:
            raise ValueError("official_point_requires_t_and_p")
        timestamp = _official_timestamp(raw_point["t"])
        minute = timestamp // 60
        if minute < start_minute or minute > end_minute:
            continue
        price = _official_price(raw_point["p"])
        raw_count += 1
        previous = per_minute.get(minute)
        if previous is None:
            per_minute[minute] = (timestamp, price)
        elif timestamp >= previous[0]:
            per_minute[minute] = (timestamp, price)
            superseded_count += 1
        else:
            superseded_count += 1

    selected = sorted(per_minute.values())
    neutral_rejected_count = sum(price in NEUTRAL_PRICES for _, price in selected)
    points = tuple(
        NormalizedPricePoint(
            timestamp_utc=datetime.fromtimestamp(timestamp, tz=UTC),
            price=price,
        )
        for timestamp, price in selected
        if price not in NEUTRAL_PRICES
    )
    accepted_minutes = {
        int(point.timestamp_utc.timestamp()) // 60 for point in points
    }
    current_gap = 0
    maximum_gap = 0
    for minute in range(start_minute, end_minute + 1):
        if minute in accepted_minutes:
            current_gap = 0
        else:
            current_gap += 1
            maximum_gap = max(maximum_gap, current_gap)
    expected_minutes = window.expected_minutes
    coverage_ratio = Decimal(len(points)) / Decimal(expected_minutes)
    entry_present = start_minute in accepted_minutes
    isolated_anomaly_count = sum(
        _is_isolated_boundary_anomaly(points[index - 1], point, points[index + 1])
        for index, point in enumerate(points[1:-1], start=1)
    )
    reasons: list[PriceQualityReason] = []
    if coverage_ratio < MIN_COVERAGE_RATIO:
        reasons.append(
            PriceQualityReason(
                code="coverage_below_minimum",
                expected=MIN_COVERAGE_RATIO,
                actual=coverage_ratio,
            )
        )
    if maximum_gap > 5:
        reasons.append(
            PriceQualityReason(
                code="maximum_gap_exceeded", expected=5, actual=maximum_gap
            )
        )
    if not entry_present:
        reasons.append(
            PriceQualityReason(
                code="entry_minute_missing", expected=True, actual=False
            )
        )
    if isolated_anomaly_count:
        reasons.append(
            PriceQualityReason(
                code="isolated_boundary_anomaly",
                expected=0,
                actual=isolated_anomaly_count,
            )
        )
    return PriceHistoryAssessment(
        points=points,
        raw_count=raw_count,
        superseded_count=superseded_count,
        neutral_rejected_count=neutral_rejected_count,
        expected_minutes=expected_minutes,
        coverage_ratio=coverage_ratio,
        max_consecutive_missing_minutes=maximum_gap,
        entry_present=entry_present,
        isolated_anomaly_count=isolated_anomaly_count,
        reasons=tuple(reasons),
    )
