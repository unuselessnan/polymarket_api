from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from polymarket_dashboard.cross_market.models import (
    BookSide,
    CanonicalEvent,
    CanonicalMarket,
    EventMatch,
    MarketKind,
    MarketMatch,
    MatchRejection,
    OrderBookLevel,
)
from polymarket_dashboard.cross_market.monitor import (
    BookSnapshot,
    CrossMarketMonitor,
    DiscoveredMarket,
    DiscoverySnapshot,
    FetchSnapshot,
)
from polymarket_dashboard.cross_market.source import OfficialCrossMarketSource

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)
D = Decimal


def book(platform: str, outcome: str, price: str, observed_at: datetime = NOW) -> BookSide:
    return BookSide(
        platform=platform,
        outcome=outcome,
        levels=(OrderBookLevel(price=D(price), size=D("1000")),),
        market_id=f"{platform}-market",
        market_url=f"https://example.test/{platform}",
        observed_at=observed_at,
    )


def snapshot(*, kickoff: datetime, observed_at: datetime = NOW) -> BookSnapshot:
    poly_event = CanonicalEvent(
        "polymarket",
        f"poly-{kickoff.timestamp()}",
        "Team A vs. Team B",
        "Team A",
        "Team B",
        ("Team A",),
        ("Team B",),
        "League",
        kickoff,
        "https://polymarket.com/event/test",
    )
    sx_event = CanonicalEvent(
        "sx",
        f"item-{kickoff.timestamp()}",
        "Team A vs. Team B",
        "Team A",
        "Team B",
        ("Team A",),
        ("Team B",),
        "League",
        kickoff,
        "https://sx.bet/",
    )
    poly_market = CanonicalMarket(
        "polymarket",
        "poly-market",
        poly_event.event_id,
        MarketKind.TOTALS,
        "total",
        D("2.5"),
        "Over",
        "Under",
        "poly-over",
        "poly-under",
        poly_event.market_url,
        "regulation",
        "refund",
        "condition",
    )
    sx_market = CanonicalMarket(
        "sx",
        "sx-market",
        sx_event.event_id,
        MarketKind.TOTALS,
        "total",
        D("2.5"),
        "Over",
        "Under",
        "sx-over",
        "sx-under",
        sx_event.market_url,
        "regulation",
        "refund",
    )
    return BookSnapshot(
        event_match=EventMatch(poly_event, sx_event, 0, D("1"), D("1")),
        market_match=MarketMatch(poly_market, sx_market),
        polymarket_one=book("polymarket", "Over", "0.40", observed_at),
        polymarket_two=book("polymarket", "Under", "0.60", observed_at),
        sx_one=book("sx", "Over", "0.55", observed_at),
        sx_two=book("sx", "Under", "0.50", observed_at),
    )


class FakeSource:
    def __init__(self, items):
        self.items = tuple(items)
        self.discover_calls = 0
        self.fetch_calls = 0
        self.fail_fetch = False
        self.last_end_time = None
        self.rejections = ()

    def discover(self, *, now, end_time):
        self.discover_calls += 1
        self.last_end_time = end_time
        return DiscoverySnapshot(
            items=tuple(
                DiscoveredMarket(item.event_match, item.market_match) for item in self.items
            ),
            errors=(),
            rejection_count=len(self.rejections),
            rejections=self.rejections,
        )

    def fetch(self, discovery, *, now):
        self.fetch_calls += 1
        if self.fail_fetch:
            raise RuntimeError("orderbook unavailable")
        return FetchSnapshot(items=self.items, errors=())


def test_monitor_discovers_every_five_minutes_and_refreshes_books_each_call():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)

    monitor.refresh(now=NOW)
    monitor.refresh(now=NOW + timedelta(seconds=60))
    monitor.refresh(now=NOW + timedelta(seconds=301))

    assert source.discover_calls == 2
    assert source.fetch_calls == 3


def test_monitor_uses_configured_future_window_for_discovery():
    source = FakeSource([])
    monitor = CrossMarketMonitor(source, window=timedelta(hours=6))

    monitor.refresh(now=NOW)

    assert source.last_end_time == NOW + timedelta(hours=6)


def test_monitor_returns_only_positive_fresh_upcoming_rows_sorted_by_kickoff():
    source = FakeSource(
        [
            snapshot(kickoff=NOW + timedelta(hours=4)),
            snapshot(kickoff=NOW + timedelta(hours=2)),
            snapshot(kickoff=NOW - timedelta(minutes=1)),
        ]
    )
    monitor = CrossMarketMonitor(source)
    monitor.refresh(now=NOW)

    rows = monitor.opportunities(capital_usdc=D("100"), now=NOW)

    assert [row.kickoff for row in rows] == [
        NOW + timedelta(hours=2),
        NOW + timedelta(hours=4),
    ]
    assert all(row.worst_profit > 0 for row in rows)
    assert all(row.total_capital == D("100.00") for row in rows)


def test_monitor_hides_a_positive_top_price_gap_after_dynamic_fees_make_it_lose():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=BookSide(
            platform="polymarket",
            outcome="Over",
            levels=(OrderBookLevel(D("0.49"), D("1000")),),
            fee_rate=D("0.05"),
            observed_at=NOW,
        ),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW)

    assert D("0.49") + D("0.50") < D("1")
    assert monitor.opportunities(capital_usdc=D("100"), now=NOW) == []


def test_monitor_hides_a_profitable_best_price_when_full_capital_depth_is_missing():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=BookSide(
            platform="polymarket",
            outcome="Over",
            levels=(OrderBookLevel(D("0.40"), D("10")),),
            observed_at=NOW,
        ),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW)

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW) == []


def test_monitor_hides_an_exactly_zero_profit_allocation():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.50"),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW)

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW) == []


def test_monitor_hides_stale_books_and_exposes_fetch_failures_without_old_rows():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    monitor.refresh(now=NOW)

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW + timedelta(seconds=91)) == []

    source.fail_fetch = True
    monitor.refresh(now=NOW + timedelta(seconds=92))

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW + timedelta(seconds=92)) == []
    health = monitor.health(now=NOW + timedelta(seconds=92))
    assert health.status == "error"
    assert "orderbook unavailable" in health.errors[0]


def test_health_summarizes_in_memory_strict_match_rejection_reasons():
    source = FakeSource([])
    source.rejections = (
        MatchRejection("one", "no_strict_market_match"),
        MatchRejection("two", "no_strict_market_match"),
        MatchRejection("three", "ambiguous_event_match"),
    )
    monitor = CrossMarketMonitor(source)

    monitor.refresh(now=NOW)
    health = monitor.health(now=NOW)

    assert health.rejection_count == 3
    assert health.rejection_reasons == (
        "ambiguous_event_match: 1",
        "no_strict_market_match: 2",
    )


def test_monitor_detail_can_recalculate_a_manual_ratio():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    monitor.refresh(now=NOW)
    opportunity = monitor.opportunities(capital_usdc=D("100"), now=NOW)[0]

    detail = monitor.detail(
        opportunity.opportunity_id,
        capital_usdc=D("100"),
        yes_stake_usdc=D("60"),
        now=NOW,
    )

    assert detail is not None
    assert detail.yes_leg.stake == D("60.00")
    assert detail.no_leg.stake == D("40.00")
    assert detail.worst_profit < 0


def test_monitor_detail_removes_an_opportunity_after_kickoff():
    kickoff = NOW + timedelta(seconds=30)
    source = FakeSource([snapshot(kickoff=kickoff)])
    monitor = CrossMarketMonitor(source)
    monitor.refresh(now=NOW)
    opportunity = monitor.opportunities(capital_usdc=D("100"), now=NOW)[0]

    detail = monitor.detail(
        opportunity.opportunity_id,
        capital_usdc=D("100"),
        now=kickoff,
    )

    assert detail is None


def test_official_source_rejects_actual_request_completion_skew():
    item = snapshot(kickoff=NOW + timedelta(hours=2))

    class Clob:
        def get_order_books(self, _token_ids):
            return {}

        def get_clob_market_info(self, _condition_id):
            return {}

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, _market_hashes, *, usdc_address):
            assert usdc_address == "0x-usdc"
            return []

    observed_times = iter((NOW, NOW + timedelta(seconds=20)))
    source = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: next(observed_times),
    )
    result = source.fetch(
        DiscoverySnapshot(
            items=(DiscoveredMarket(item.event_match, item.market_match),),
        ),
        now=NOW,
    )

    assert result.items == ()
    assert result.errors == ("cross-platform snapshot skew exceeds 10 seconds",)
