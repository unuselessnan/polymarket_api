from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from polymarket_dashboard.archive import (
    NormalizedPricePoint,
    PriceWindow,
    assess_price_history,
    build_price_window,
)


def utc_datetime(minute: int, second: int = 0) -> datetime:
    return datetime(2026, 7, 21, 12, minute, second, tzinfo=UTC)


def official_row(timestamp: datetime, price: str) -> dict:
    return {"t": int(timestamp.timestamp()), "p": price}


def window_for_minutes(expected_minutes: int):
    start = utc_datetime(0)
    return build_price_window(
        kickoff=start + timedelta(minutes=30),
        finished=start + timedelta(minutes=expected_minutes - 1),
    )


def rows_for_minutes(expected_minutes: int, *, missing: set[int] | None = None):
    missing = missing or set()
    start = utc_datetime(0)
    return [
        official_row(start + timedelta(minutes=offset, seconds=5), "0.42")
        for offset in range(expected_minutes)
        if offset not in missing
    ]


def test_price_window_spans_kickoff_minus_thirty_through_finish_minutes():
    kickoff = utc_datetime(30, 45)
    finished = datetime(2026, 7, 21, 13, 2, 59, tzinfo=UTC)

    window = build_price_window(kickoff=kickoff, finished=finished)

    assert window.start_utc == utc_datetime(0)
    assert window.end_utc == datetime(2026, 7, 21, 13, 2, tzinfo=UTC)
    assert window.expected_minutes == 63


@pytest.mark.parametrize(
    ("kickoff", "expected_start"),
    [
        (
            datetime(2026, 3, 8, 3, 15, tzinfo=ZoneInfo("America/New_York")),
            datetime(2026, 3, 8, 6, 45, tzinfo=UTC),
        ),
        (
            datetime(
                2026,
                11,
                1,
                1,
                15,
                tzinfo=ZoneInfo("America/New_York"),
                fold=1,
            ),
            datetime(2026, 11, 1, 5, 45, tzinfo=UTC),
        ),
    ],
)
def test_price_window_subtracts_thirty_minutes_on_the_utc_timeline(
    kickoff, expected_start
):
    finished = kickoff.astimezone(UTC) + timedelta(hours=2)

    window = build_price_window(kickoff=kickoff, finished=finished)

    assert window.start_utc == expected_start


@pytest.mark.parametrize(
    ("start", "end", "expected_minutes", "reason"),
    [
        (
            "2026-07-21T12:00:00Z",
            utc_datetime(1),
            2,
            "start_utc_must_be_datetime",
        ),
        (
            datetime(2026, 7, 21, 12, 0),
            utc_datetime(1),
            2,
            "start_utc_must_be_timezone_aware",
        ),
        (
            utc_datetime(0),
            datetime(2026, 7, 21, 12, 1),
            2,
            "end_utc_must_be_timezone_aware",
        ),
        (
            datetime(2026, 7, 21, 8, 0, tzinfo=ZoneInfo("America/New_York")),
            utc_datetime(1),
            2,
            "start_utc_must_be_utc",
        ),
        (
            utc_datetime(0, 1),
            utc_datetime(1),
            2,
            "start_utc_must_be_minute_aligned",
        ),
        (
            utc_datetime(1),
            utc_datetime(0),
            1,
            "end_precedes_start",
        ),
        (
            utc_datetime(0),
            utc_datetime(1),
            2.0,
            "expected_minutes_must_be_integer",
        ),
        (
            utc_datetime(0),
            utc_datetime(1),
            0,
            "expected_minutes_must_be_positive",
        ),
        (
            utc_datetime(0),
            utc_datetime(2),
            2,
            "expected_minutes_must_match_inclusive_duration",
        ),
    ],
)
def test_direct_price_window_construction_enforces_all_invariants(
    start, end, expected_minutes, reason
):
    with pytest.raises(ValueError, match=reason):
        PriceWindow(
            start_utc=start,
            end_utc=end,
            expected_minutes=expected_minutes,
        )


@pytest.mark.parametrize(
    ("kickoff", "finished", "reason"),
    [
        (
            datetime(2026, 7, 21, 12, 30),
            utc_datetime(2),
            "kickoff_must_be_timezone_aware",
        ),
        (
            utc_datetime(30),
            datetime(2026, 7, 21, 13, 2),
            "finished_must_be_timezone_aware",
        ),
    ],
)
def test_build_price_window_rejects_naive_datetimes(kickoff, finished, reason):
    with pytest.raises(ValueError, match=reason):
        build_price_window(kickoff=kickoff, finished=finished)


def test_latest_official_timestamp_wins_before_exact_neutral_filtering():
    window = build_price_window(kickoff=utc_datetime(30), finished=utc_datetime(2))
    rows = [
        official_row(utc_datetime(0, 5), "0.4995"),
        official_row(utc_datetime(0, 50), "0.42"),
        official_row(utc_datetime(1, 5), "0.41"),
        official_row(utc_datetime(1, 50), "0.5000"),
        official_row(utc_datetime(2, 30), "0.5005"),
    ]

    result = assess_price_history(rows, window=window)

    assert result.points == (
        NormalizedPricePoint(timestamp_utc=utc_datetime(0, 50), price=Decimal("0.42")),
    )
    assert result.raw_count == 5
    assert result.superseded_count == 2
    assert result.neutral_rejected_count == 2
    assert result.accepted_count == 1


@pytest.mark.parametrize(
    ("field", "malformed", "reason"),
    [
        ("t", " 1784635200 ", "invalid_official_timestamp"),
        ("t", Decimal("1784635200.5"), "invalid_official_timestamp"),
        ("p", " 0.42 ", "invalid_official_price"),
    ],
)
def test_malformed_official_timestamps_and_prices_are_rejected(
    field, malformed, reason
):
    window = window_for_minutes(1)
    row = official_row(utc_datetime(0, 5), "0.42")
    row[field] = malformed

    with pytest.raises(ValueError, match=reason):
        assess_price_history([row], window=window)


def test_coverage_accepts_exactly_eighty_percent_and_rejects_below_it():
    window = window_for_minutes(10)

    boundary = assess_price_history(
        rows_for_minutes(10, missing={8, 9}), window=window
    )
    below = assess_price_history(
        rows_for_minutes(10, missing={7, 8, 9}), window=window
    )

    assert boundary.expected_minutes == 10
    assert boundary.coverage_ratio == Decimal("0.8")
    assert boundary.accepted
    assert below.coverage_ratio == Decimal("0.7")
    assert not below.accepted
    coverage_reason = next(
        reason for reason in below.reasons if reason.code == "coverage_below_minimum"
    )
    assert coverage_reason.expected == Decimal("0.80")


def test_maximum_gap_accepts_five_but_rejects_six_including_trailing_minutes():
    window = window_for_minutes(61)
    five_missing = set(range(56, 61))
    six_missing = set(range(55, 61))

    five = assess_price_history(
        rows_for_minutes(61, missing=five_missing), window=window
    )
    six = assess_price_history(
        rows_for_minutes(61, missing=six_missing), window=window
    )

    assert five.coverage_ratio >= Decimal("0.90")
    assert five.max_consecutive_missing_minutes == 5
    assert five.accepted
    assert six.coverage_ratio >= Decimal("0.90")
    assert six.max_consecutive_missing_minutes == 6
    assert not six.accepted
    assert "maximum_gap_exceeded" in {reason.code for reason in six.reasons}


def test_entry_minute_requires_its_own_accepted_official_point():
    window = window_for_minutes(61)

    result = assess_price_history(rows_for_minutes(61, missing={0}), window=window)

    assert result.coverage_ratio >= Decimal("0.90")
    assert not result.entry_present
    assert not result.accepted
    assert "entry_minute_missing" in {reason.code for reason in result.reasons}


@pytest.mark.parametrize(
    "prices",
    [
        ["0.96", "0", "0.98"],
        ["0.04", "1", "0.02"],
    ],
)
def test_isolated_zero_or_one_between_stable_opposite_boundary_neighbors_fails(prices):
    window = window_for_minutes(3)
    rows = [
        official_row(utc_datetime(offset, 5), price)
        for offset, price in enumerate(prices)
    ]

    result = assess_price_history(rows, window=window)

    assert tuple(point.price for point in result.points) == tuple(map(Decimal, prices))
    assert result.isolated_anomaly_count == 1
    assert not result.accepted
    assert "isolated_boundary_anomaly" in {reason.code for reason in result.reasons}


def test_long_lived_and_one_sided_exact_boundary_prices_remain_legal():
    window = window_for_minutes(9)
    prices = ["0", "0", "0", "1", "1", "1", "0.96", "0.97", "0"]
    rows = [
        official_row(utc_datetime(offset, 5), price)
        for offset, price in enumerate(prices)
    ]

    result = assess_price_history(rows, window=window)

    assert result.accepted
    assert result.isolated_anomaly_count == 0
    assert tuple(point.price for point in result.points) == tuple(map(Decimal, prices))
