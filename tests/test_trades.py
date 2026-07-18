from datetime import UTC, datetime

from polymarket_dashboard.models import MarketSeries
from polymarket_dashboard.trades import fetch_trade_histories


class FakeTradeClient:
    def get_market_trades(self, condition_id, *, start_ts, end_ts):
        assert start_ts == 1783278000
        assert end_ts == 1783285200
        if condition_id == "condition-0-1":
            return []
        assert condition_id == "condition-1-0"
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
                "timestamp": 1783281301,
                "price": 0.4995,
                "side": "SELL",
                "size": 1,
                "transactionHash": "0xneutral-a",
            },
            {
                "asset": "token-1-0",
                "timestamp": 1783281302,
                "price": 0.5,
                "side": "SELL",
                "size": 1,
                "transactionHash": "0xneutral-b",
            },
            {
                "asset": "token-1-0",
                "timestamp": 1783281303,
                "price": 0.5005,
                "side": "SELL",
                "size": 1,
                "transactionHash": "0xneutral-c",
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


def score_series(score):
    return MarketSeries(
        market_id=f"market-{score}",
        event_id="636345",
        event_title="Exact Score",
        market_type="soccer_exact_score",
        label=score,
        outcome_index=0,
        outcome_label="Yes",
        token_id=f"token-{score}",
        condition_id=f"condition-{score}",
    )


def test_fetch_trade_histories_filters_selected_tokens_and_normalizes_executions():
    result = fetch_trade_histories(
        (score_series("1-0"), score_series("0-1")),
        start_ts=1783278000,
        end_ts=1783285200,
        client=FakeTradeClient(),
    )

    assert result.failures == {}
    assert set(result.trades) == {"token-1-0", "token-0-1"}
    assert [point.side for point in result.trades["token-1-0"]] == ["SELL"]
    assert [point.price for point in result.trades["token-1-0"]] == [0.31]
    assert result.trades["token-1-0"][0].timestamp_utc == datetime(
        2026, 7, 5, 19, 55, tzinfo=UTC
    )
    assert result.trades["token-0-1"] == ()


def test_fetch_trade_histories_preserves_market_failure_for_retry():
    class BrokenClient:
        def get_market_trades(self, condition_id, *, start_ts, end_ts):
            raise RuntimeError("temporary")

    result = fetch_trade_histories(
        (score_series("1-0"),),
        start_ts=1783278000,
        end_ts=1783285200,
        client=BrokenClient(),
    )

    assert result.trades == {}
    assert result.failures == {"token-1-0": "temporary"}


def test_fetch_trade_histories_preserves_success_when_another_score_fails():
    class PartialMarketClient:
        def get_market_trades(self, condition_id, *, start_ts, end_ts):
            assert start_ts == 1783278000
            assert end_ts == 1783285200
            if condition_id == "condition-0-1":
                raise RuntimeError("temporary")
            return [
                {
                    "asset": "token-1-0",
                    "timestamp": 1783281300,
                    "price": 0.31,
                    "side": "SELL",
                    "size": 100,
                    "transactionHash": "0xsell",
                }
            ]

    series = (
        MarketSeries(
            market_id="market-1-0",
            event_id="636345",
            event_title="Exact Score",
            market_type="soccer_exact_score",
            label="1-0",
            outcome_index=0,
            outcome_label="Yes",
            token_id="token-1-0",
            condition_id="condition-1-0",
        ),
        MarketSeries(
            market_id="market-0-1",
            event_id="636345",
            event_title="Exact Score",
            market_type="soccer_exact_score",
            label="0-1",
            outcome_index=0,
            outcome_label="Yes",
            token_id="token-0-1",
            condition_id="condition-0-1",
        ),
    )

    result = fetch_trade_histories(
        series,
        start_ts=1783278000,
        end_ts=1783285200,
        client=PartialMarketClient(),
    )

    assert set(result.trades) == {"token-1-0"}
    assert result.trades["token-1-0"][0].side == "SELL"
    assert result.failures == {"token-0-1": "temporary"}
