from datetime import UTC, datetime

from polymarket_dashboard.models import EventGroup, MarketInfo


def market_payload(**overrides):
    payload = {
        "id": "2754705",
        "question": "Exact Score: Brazil 0 - 0 Norway?",
        "groupItemTitle": "Brazil 0 - 0 Norway",
        "sportsMarketType": "soccer_exact_score",
        "conditionId": "0xcondition",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": '["yes-token", "no-token"]',
        "volumeNum": 609943.41,
        "closed": True,
        "enableOrderBook": True,
        "startDate": "2026-07-01T10:03:40Z",
        "closedTime": "2026-07-05T22:15:43Z",
        "outcomePrices": '["0", "1"]',
        "orderPriceMinTickSize": 0.001,
    }
    payload.update(overrides)
    return payload


def test_market_info_maps_primary_and_reverse_outcomes_to_matching_tokens():
    market = MarketInfo.from_api(market_payload())

    primary = market.to_series(0, event_id="654635", event_title="Exact Score")
    reverse = market.to_series(1, event_id="654635", event_title="Exact Score")

    assert primary.token_id == "yes-token"
    assert primary.outcome_label == "Yes"
    assert primary.label == "Brazil 0 - 0 Norway"
    assert primary.condition_id == "0xcondition"
    assert primary.closed_time == datetime(2026, 7, 5, 22, 15, 43, tzinfo=UTC)
    assert primary.min_tick_size == 0.001
    assert market.condition_id == "0xcondition"
    assert market.min_tick_size == 0.001
    assert reverse.token_id == "no-token"
    assert reverse.outcome_label == "No"


def test_market_info_marks_mismatched_outcomes_and_tokens_unavailable():
    market = MarketInfo.from_api(market_payload(clobTokenIds='["yes-token"]'))

    assert market.unavailable_reason == "outcomes 与 clobTokenIds 数量不一致"
    assert market.available_outcome_indexes == ()


def test_market_info_marks_missing_clob_tokens_unavailable():
    market = MarketInfo.from_api(market_payload(clobTokenIds=None))

    assert market.unavailable_reason == "缺少 CLOB token"
    assert market.available_outcome_indexes == ()


def test_market_info_marks_disabled_order_book_unavailable():
    market = MarketInfo.from_api(market_payload(enableOrderBook=False))

    assert market.unavailable_reason == "订单簿未启用"
    assert market.available_outcome_indexes == ()


def test_market_info_rejects_missing_or_invalid_tick_size():
    assert (
        MarketInfo.from_api(market_payload(orderPriceMinTickSize=None)).min_tick_size
        is None
    )
    assert MarketInfo.from_api(market_payload(orderPriceMinTickSize=0)).min_tick_size is None
    assert (
        MarketInfo.from_api(
            market_payload(orderPriceMinTickSize="invalid")
        ).min_tick_size
        is None
    )


def test_market_info_preserves_official_totals_line():
    market = MarketInfo.from_api(
        market_payload(
            sportsMarketType="totals",
            groupItemTitle="O/U 2.5",
            outcomes='["Over", "Under"]',
            line=2.5,
        )
    )

    assert market.line == 2.5


def test_market_info_marks_missing_or_non_finite_line_unavailable_to_discovery():
    assert MarketInfo.from_api(market_payload(line=None)).line is None
    assert MarketInfo.from_api(market_payload(line="invalid")).line is None


def test_event_group_reads_official_nested_series_ids_and_ignores_malformed_entries():
    event = EventGroup.from_api(
        {
            "id": "654615",
            "series": [
                {"id": 101, "slug": "premier-league-2026"},
                {"slug": "missing-id"},
                None,
                {"id": "202"},
            ],
        }
    )

    assert event.series_ids == ("101", "202")
