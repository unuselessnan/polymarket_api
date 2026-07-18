from datetime import UTC, datetime

import pytest

from polymarket_dashboard.history import fetch_price_histories
from polymarket_dashboard.models import MarketSeries, PricePoint


def series(
    token_id: str, *, closed_time: datetime | None = None
) -> MarketSeries:
    return MarketSeries(
        market_id=f"market-{token_id}",
        event_id="654635",
        event_title="Brazil vs. Norway - Exact Score",
        market_type="soccer_exact_score",
        label=token_id,
        outcome_index=0,
        outcome_label="Yes",
        token_id=token_id,
        closed_time=closed_time,
    )


class FakeClobClient:
    def __init__(self):
        self.calls = []

    def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
        self.calls.append(tuple(token_ids))
        return {
            token_id: [{"t": 1782900000, "p": 0.42}]
            for token_id in token_ids
        }


@pytest.mark.parametrize(
    ("token_count", "expected_batch_sizes"),
    [(20, [20]), (21, [20, 1]), (137, [20, 20, 20, 20, 20, 20, 17])],
)
def test_fetch_price_histories_chunks_twenty_tokens_and_maps_price_points(
    token_count, expected_batch_sizes
):
    client = FakeClobClient()
    selected = [series(f"token-{index}") for index in range(token_count)]

    result = fetch_price_histories(
        selected,
        start_ts=1782900000,
        end_ts=1783290600,
        fidelity=1,
        client=client,
    )

    assert [len(call) for call in client.calls] == expected_batch_sizes
    assert result.histories["token-0"] == (
        PricePoint(
            timestamp_utc=datetime.fromtimestamp(1782900000, tz=UTC),
            probability=0.42,
        ),
    )
    assert result.failures == {}
    assert result.failed_batches == 0


def test_fetch_price_histories_keeps_empty_official_history_without_fabrication():
    class EmptyHistoryClient(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            self.calls.append(tuple(token_ids))
            return {}

    result = fetch_price_histories(
        [series("empty-token")],
        start_ts=1782900000,
        end_ts=1783290600,
        fidelity=1,
        client=EmptyHistoryClient(),
    )

    assert result.histories == {"empty-token": ()}
    assert result.failures == {}


def test_fetch_price_histories_rejects_neutral_prices_and_reports_quality():
    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "token-1": [
                    {"t": 1782900000, "p": "0.4994"},
                    {"t": 1782900060, "p": "0.4995"},
                    {"t": 1782900120, "p": "0.5000"},
                    {"t": 1782900180, "p": "0.5005"},
                    {"t": 1782900240, "p": "0.5006"},
                ]
            }

    result = fetch_price_histories(
        [series("token-1")],
        start_ts=1782900000,
        end_ts=1782900240,
        fidelity=1,
        client=Client(),
    )

    assert [point.probability for point in result.histories["token-1"]] == [
        0.4994,
        0.5006,
    ]
    quality = result.quality["token-1"]
    assert quality.source == "Polymarket CLOB /batch-prices-history"
    assert quality.raw_points == 5
    assert quality.accepted_points == 2
    assert quality.rejected_neutral_points == 3
    assert quality.expected_minutes == 5
    assert quality.missing_minutes == 3
    assert quality.fetched_at_utc.tzinfo is UTC


def test_fetch_price_histories_keeps_last_point_per_minute_and_reports_gaps():
    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "token-1": [
                    {"t": 1782900010, "p": 0.20},
                    {"t": 1782900050, "p": 0.21},
                    {"t": 1782900125, "p": 0.30},
                ]
            }

    result = fetch_price_histories(
        [series("token-1")],
        start_ts=1782900000,
        end_ts=1782900179,
        fidelity=1,
        client=Client(),
    )

    assert [
        (int(point.timestamp_utc.timestamp()), point.probability)
        for point in result.histories["token-1"]
    ] == [
        (1782900050, 0.21),
        (1782900125, 0.30),
    ]
    quality = result.quality["token-1"]
    assert quality.expected_minutes == 3
    assert quality.missing_minutes == 1


def test_fetch_price_histories_keeps_successful_batches_when_one_batch_fails():
    class FailingSecondBatchClient(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            if token_ids[0] == "token-20":
                raise RuntimeError("CLOB unavailable")
            return super().get_batch_price_history(
                token_ids,
                start_ts=start_ts,
                end_ts=end_ts,
                fidelity=fidelity,
            )

    client = FailingSecondBatchClient()
    selected = [series(f"token-{index}") for index in range(21)]

    result = fetch_price_histories(
        selected,
        start_ts=1782900000,
        end_ts=1783290600,
        fidelity=1,
        client=client,
    )

    assert len(result.histories) == 20
    assert result.failures == {"token-20": "CLOB unavailable"}
    assert result.failed_batches == 1


def test_fetch_price_histories_preserves_raw_points_through_each_token_close():
    close = datetime.fromtimestamp(1782900120, tz=UTC)

    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "token-1": [
                    {"t": 1782900060, "p": 0.50},
                    {"t": 1782900000, "p": 0.42},
                    {"t": 1782900060, "p": 0.55},
                    {"t": 1782900180, "p": 0.9995},
                ]
            }

    result = fetch_price_histories(
        [series("token-1", closed_time=close)],
        start_ts=1782900000,
        end_ts=1782900300,
        fidelity=1,
        client=Client(),
    )

    assert [
        (int(point.timestamp_utc.timestamp()), point.probability)
        for point in result.histories["token-1"]
    ] == [
        (1782900000, 0.42),
        (1782900060, 0.55),
    ]
    assert result.failures == {}


@pytest.mark.parametrize(
    "invalid_point",
    [
        {"t": 1782900000, "p": float("nan")},
        {"t": 1782900000, "p": 1.01},
        {"p": 0.50},
        {"t": 1782899999, "p": 0.50},
    ],
)
def test_fetch_price_histories_rejects_only_the_token_with_an_invalid_point(
    invalid_point,
):
    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "valid-token": [{"t": 1782900000, "p": 0.42}],
                "invalid-token": [invalid_point],
            }

    result = fetch_price_histories(
        [series("valid-token"), series("invalid-token")],
        start_ts=1782900000,
        end_ts=1782900300,
        fidelity=1,
        client=Client(),
    )

    assert result.histories["valid-token"][0].probability == 0.42
    assert "invalid-token" not in result.histories
    assert set(result.failures) == {"invalid-token"}
    assert result.failed_batches == 0


def test_fetch_price_histories_rejects_a_batch_with_an_unknown_response_token():
    class Client(FakeClobClient):
        def get_batch_price_history(self, token_ids, *, start_ts, end_ts, fidelity):
            return {
                "token-1": [{"t": 1782900000, "p": 0.42}],
                "unknown-token": [{"t": 1782900000, "p": 0.99}],
            }

    result = fetch_price_histories(
        [series("token-1"), series("token-2")],
        start_ts=1782900000,
        end_ts=1782900300,
        fidelity=1,
        client=Client(),
    )

    assert result.histories == {}
    assert set(result.failures) == {"token-1", "token-2"}
    assert all("未知 token" in message for message in result.failures.values())
    assert result.failed_batches == 1
