from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from polymarket_dashboard.api import ClobClient, GammaClient
from polymarket_dashboard.cross_market.clients import SxBetClient, sx_orders_to_books
from polymarket_dashboard.cross_market.models import CanonicalMarket, MarketKind

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)


def test_gamma_lists_open_soccer_events_with_a_rolling_window():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"events": [{"id": "event-1"}], "next_cursor": None})

    client = GammaClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    events = client.list_events_by_tag(
        "soccer",
        start_time_min=NOW,
        start_time_max=NOW + timedelta(hours=24),
    )

    assert events == [{"id": "event-1"}]
    params = requests[0].url.params
    assert params["tag_slug"] == "soccer"
    assert params["closed"] == "false"
    assert params["start_time_min"] == NOW.isoformat()
    assert params["start_time_max"] == (NOW + timedelta(hours=24)).isoformat()


def test_gamma_lists_every_keyset_page_for_the_rolling_window():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "after_cursor" not in request.url.params:
            return httpx.Response(
                200,
                json={"events": [{"id": "event-1"}], "next_cursor": "page-two"},
            )
        return httpx.Response(
            200,
            json={"events": [{"id": "event-2"}], "next_cursor": None},
        )

    client = GammaClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    events = client.list_events_by_tag(
        "soccer",
        start_time_min=NOW,
        start_time_max=NOW + timedelta(hours=24),
    )

    assert [event["id"] for event in events] == ["event-1", "event-2"]
    assert requests[1].url.params["after_cursor"] == "page-two"


def test_gamma_rejects_a_repeated_keyset_cursor_instead_of_accepting_partial_data():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"events": [], "next_cursor": "stuck"})

    client = GammaClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    with pytest.raises(RuntimeError, match="repeated pagination cursor"):
        client.list_events_by_tag(
            "soccer",
            start_time_min=NOW,
            start_time_max=NOW + timedelta(hours=24),
        )


def test_gamma_lists_markets_opened_since_with_inclusive_cutoff_and_pagination():
    requests: list[httpx.Request] = []
    cutoff = NOW - timedelta(hours=3)
    first_page = [
        {
            "id": f"market-{index}",
            "acceptingOrdersTimestamp": (NOW - timedelta(minutes=index)).isoformat(),
        }
        for index in range(100)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.params["offset"] == "0":
            return httpx.Response(200, json=first_page)
        return httpx.Response(
            200,
            json=[
                {"id": "boundary", "acceptingOrdersTimestamp": cutoff.isoformat()},
                {
                    "id": "too-old",
                    "acceptingOrdersTimestamp": (cutoff - timedelta(seconds=1)).isoformat(),
                },
            ],
        )

    client = GammaClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    markets = client.list_markets_opened_since("100350", cutoff=cutoff)

    assert [market["id"] for market in markets][-1] == "boundary"
    assert len(markets) == 101
    assert [request.url.params["offset"] for request in requests] == ["0", "100"]
    params = requests[0].url.params
    assert params["limit"] == "100"
    assert params["order"] == "acceptingOrdersTimestamp"
    assert params["ascending"] == "false"
    assert params["closed"] == "false"
    assert params["tag_id"] == "100350"
    assert params["related_tags"] == "true"


def test_gamma_markets_opened_since_rejects_repeated_page():
    page = [
        {
            "id": f"market-{index}",
            "acceptingOrdersTimestamp": (NOW - timedelta(seconds=index)).isoformat(),
        }
        for index in range(100)
    ]
    client = GammaClient(
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=page))
        )
    )

    with pytest.raises(RuntimeError, match="repeated"):
        client.list_markets_opened_since("64", cutoff=NOW - timedelta(hours=3))


def test_gamma_markets_opened_since_rejects_non_list_response():
    client = GammaClient(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(200, json={"markets": []})
            )
        )
    )

    with pytest.raises(ValueError, match="list"):
        client.list_markets_opened_since("64", cutoff=NOW - timedelta(hours=3))


def test_gamma_markets_opened_since_rejects_increasing_official_order():
    client = GammaClient(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json=[
                        {
                            "id": "older",
                            "acceptingOrdersTimestamp": (NOW - timedelta(minutes=2)).isoformat(),
                        },
                        {
                            "id": "newer",
                            "acceptingOrdersTimestamp": (NOW - timedelta(minutes=1)).isoformat(),
                        },
                    ],
                )
            )
        )
    )

    with pytest.raises(ValueError, match="descending"):
        client.list_markets_opened_since("64", cutoff=NOW - timedelta(hours=3))


def test_gamma_markets_opened_since_validates_order_past_cutoff():
    cutoff = NOW - timedelta(hours=3)
    client = GammaClient(
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(
                    200,
                    json=[
                        {
                            "id": "inside-window",
                            "acceptingOrdersTimestamp": (
                                cutoff + timedelta(minutes=1)
                            ).isoformat(),
                        },
                        {
                            "id": "too-old",
                            "acceptingOrdersTimestamp": (
                                cutoff - timedelta(seconds=1)
                            ).isoformat(),
                        },
                        {
                            "id": "unexpected-newer",
                            "acceptingOrdersTimestamp": cutoff.isoformat(),
                        },
                    ],
                )
            )
        )
    )

    with pytest.raises(ValueError, match="descending"):
        client.list_markets_opened_since("64", cutoff=cutoff)


def test_clob_fetches_batch_books_and_dynamic_market_fee_details():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/books":
            return httpx.Response(
                200,
                json=[
                    {
                        "asset_id": "yes-token",
                        "timestamp": "1784714400000",
                        "asks": [{"price": "0.41", "size": "200"}],
                    }
                ],
            )
        return httpx.Response(200, json={"fd": {"r": 0.05, "e": 1, "to": True}})

    client = ClobClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    books = client.get_order_books(["yes-token"])
    info = client.get_clob_market_info("condition")

    assert books["yes-token"]["asks"][0] == {"price": "0.41", "size": "200"}
    assert info["fd"]["r"] == 0.05
    assert requests[0].url.path == "/books"
    assert requests[0].read() == b'[{"token_id":"yes-token"}]'
    assert requests[1].url.path == "/clob-markets/condition"


def test_sx_active_markets_follow_pagination_and_filter_to_future_24_hours():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if "paginationKey" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "markets": [
                            {"marketHash": "inside", "gameTime": int(NOW.timestamp()) + 60},
                            {"marketHash": "late", "gameTime": int(NOW.timestamp()) + 90000},
                        ],
                        "nextKey": "next-page",
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {
                    "markets": [
                        {"marketHash": "boundary", "gameTime": int(NOW.timestamp()) + 86400}
                    ]
                },
            },
        )

    client = SxBetClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    markets = client.list_active_football_markets(
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert [market["marketHash"] for market in markets] == ["inside", "boundary"]
    assert calls[0].url.params["sportIds"] == "5"
    assert calls[0].url.params["gameTime"] == str(int(NOW.timestamp()))
    assert calls[1].url.params["paginationKey"] == "next-page"


def test_sx_rejects_a_repeated_pagination_key_instead_of_accepting_partial_data():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "success",
                "data": {"markets": [], "nextKey": "stuck"},
            },
        )

    client = SxBetClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    with pytest.raises(RuntimeError, match="repeated pagination cursor"):
        client.list_active_football_markets(
            start_time=NOW,
            end_time=NOW + timedelta(hours=24),
        )


def test_sx_orders_follow_every_page_for_each_market_batch():
    calls = []
    first_page = [
        {
            "orderHash": f"order-{index}",
            "marketHash": "market-1",
        }
        for index in range(1000)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        page = int(request.url.params["page"])
        data = first_page if page == 0 else [{"orderHash": "last", "marketHash": "market-1"}]
        return httpx.Response(200, json={"status": "success", "data": data})

    client = SxBetClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))

    orders = client.get_orders(["market-1"], usdc_address="0xusdc")

    assert len(orders) == 1001
    assert [call.url.params["page"] for call in calls] == ["0", "1"]
    assert all(call.url.params["perPage"] == "1000" for call in calls)


def test_sx_orders_are_converted_from_maker_to_taker_perspective_with_pending_fills():
    market = CanonicalMarket(
        platform="sx",
        market_id="market-hash",
        event_id="event",
        kind=MarketKind.TOTALS,
        proposition="total",
        line=Decimal("2.5"),
        outcome_one="Over 2.5",
        outcome_two="Under 2.5",
        outcome_one_ref="market-hash:one",
        outcome_two_ref="market-hash:two",
        market_url="https://sx.bet/market-hash",
        settlement_scope="regulation",
        void_policy="refund",
    )
    orders = [
        {
            "marketHash": "market-hash",
            "totalBetSize": "60000000",
            "fillAmount": "10000000",
            "pendingFillAmount": "10000000",
            "percentageOdds": "80000000000000000000",
            "isMakerBettingOutcomeOne": False,
            "baseToken": "0xUSDC",
            "orderStatus": "ACTIVE",
        }
    ]

    books = sx_orders_to_books(
        markets=[market],
        orders=orders,
        usdc_address="0xusdc",
        observed_at=NOW,
    )

    over = books["market-hash:one"]
    assert over.levels[0].price == Decimal("0.2")
    assert over.levels[0].size == Decimal("50")
    assert over.levels[0].price * over.levels[0].size == Decimal("10")
    assert books["market-hash:two"].levels == ()


def test_sx_order_conversion_respects_reordered_canonical_outcome_refs():
    market = CanonicalMarket(
        platform="sx",
        market_id="market-hash",
        event_id="event",
        kind=MarketKind.TOTALS,
        proposition="total",
        line=Decimal("3.5"),
        outcome_one="Over 3.5",
        outcome_two="Under 3.5",
        outcome_one_ref="market-hash:two",
        outcome_two_ref="market-hash:one",
        market_url="https://api.sx.bet/markets/find?marketHashes=market-hash",
        settlement_scope="regulation",
        void_policy="refund",
    )
    order = {
        "marketHash": "market-hash",
        "totalBetSize": "10000000",
        "fillAmount": "0",
        "pendingFillAmount": "0",
        "percentageOdds": "50000000000000000000",
        "isMakerBettingOutcomeOne": False,
        "baseToken": "0xUSDC",
        "orderStatus": "ACTIVE",
    }

    books = sx_orders_to_books(
        markets=[market],
        orders=[order],
        usdc_address="0xusdc",
        observed_at=NOW,
    )

    assert books[market.outcome_two_ref].outcome == "Under 3.5"
    assert len(books[market.outcome_two_ref].levels) == 1
    assert books[market.outcome_one_ref].levels == ()
