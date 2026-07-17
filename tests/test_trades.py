from datetime import UTC, datetime

from polymarket_dashboard.trades import fetch_trade_histories


class FakeTradeClient:
    def get_event_trades(self, event_id, *, start_ts, end_ts):
        assert event_id == "636345"
        assert start_ts == 1783278000
        assert end_ts == 1783285200
        return [
            {
                "asset": "token-1-0",
                "timestamp": 1783281300,
                "price": 0.31,
                "side": "SELL",
                "size": 100,
                "transactionHash": "0xsell",
            },
            {
                "asset": "token-1-0",
                "timestamp": 1783281200,
                "price": 0.10,
                "side": "BUY",
                "size": 50,
                "transactionHash": "0xbuy",
            },
            {
                "asset": "unselected-token",
                "timestamp": 1783281300,
                "price": 0.50,
                "side": "SELL",
                "size": 1,
                "transactionHash": "0xignored",
            },
        ]


def test_fetch_trade_histories_filters_selected_tokens_and_normalizes_executions():
    result = fetch_trade_histories(
        "636345",
        ("token-1-0", "token-0-1"),
        start_ts=1783278000,
        end_ts=1783285200,
        client=FakeTradeClient(),
    )

    assert result.failure is None
    assert set(result.trades) == {"token-1-0", "token-0-1"}
    assert [point.side for point in result.trades["token-1-0"]] == ["BUY", "SELL"]
    assert result.trades["token-1-0"][1].timestamp_utc == datetime(
        2026, 7, 5, 19, 55, tzinfo=UTC
    )
    assert result.trades["token-0-1"] == ()


def test_fetch_trade_histories_preserves_event_failure_for_retry():
    class BrokenClient:
        def get_event_trades(self, event_id, *, start_ts, end_ts):
            raise RuntimeError("temporary")

    result = fetch_trade_histories(
        "636345",
        ("token-1-0",),
        start_ts=1783278000,
        end_ts=1783285200,
        client=BrokenClient(),
    )

    assert result.trades == {}
    assert result.failure == "temporary"
