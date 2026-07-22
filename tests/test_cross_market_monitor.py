from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event

import pytest

import polymarket_dashboard.cross_market.monitor as monitor_module
import polymarket_dashboard.cross_market.source as source_module
from polymarket_dashboard.cross_market.models import (
    BookSide,
    CanonicalEvent,
    CanonicalMarket,
    EventMatch,
    MarketKind,
    MarketMatch,
    MatchRejection,
    OrderBookLevel,
    PlatformCatalog,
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


def two_market_discovery() -> DiscoverySnapshot:
    first = snapshot(kickoff=NOW + timedelta(hours=2))
    second = snapshot(kickoff=NOW + timedelta(hours=3))
    second_poly = replace(
        second.market_match.polymarket,
        market_id="poly-market-failed",
        outcome_one_ref="poly-failed-over",
        outcome_two_ref="poly-failed-under",
        condition_id="condition-failed",
    )
    second_sx = replace(
        second.market_match.sx,
        market_id="sx-market-failed",
        outcome_one_ref="sx-market-failed:one",
        outcome_two_ref="sx-market-failed:two",
    )
    return DiscoverySnapshot(
        items=(
            DiscoveredMarket(first.event_match, first.market_match),
            DiscoveredMarket(
                second.event_match,
                MarketMatch(second_poly, second_sx),
            ),
        )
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


class BlockingSource(FakeSource):
    def __init__(self, items):
        super().__init__(items)
        self.block_fetch = False
        self.started = Event()
        self.release = Event()

    def fetch(self, discovery, *, now):
        if self.block_fetch:
            self.started.set()
            if not self.release.wait(timeout=2):
                raise TimeoutError("test source was not released")
        return super().fetch(discovery, now=now)


def test_analysis_forces_discovery_for_every_explicit_run():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)

    monitor.analyze(capital_usdc=D("100"), now=NOW)
    monitor.analyze(capital_usdc=D("100"), now=NOW + timedelta(seconds=60))

    assert source.discover_calls == 2
    assert source.fetch_calls == 2


def test_monitor_uses_configured_future_window_for_discovery():
    source = FakeSource([])
    monitor = CrossMarketMonitor(source, window=timedelta(hours=6))

    monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert source.last_end_time == NOW + timedelta(hours=6)


def test_analysis_keeps_both_directions_for_each_upcoming_market():
    source = FakeSource(
        [
            snapshot(kickoff=NOW + timedelta(hours=4)),
            snapshot(kickoff=NOW + timedelta(hours=2)),
            snapshot(kickoff=NOW - timedelta(minutes=1)),
        ]
    )
    monitor = CrossMarketMonitor(source)
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    rows = [*report.profitable, *report.non_profitable]
    assert len(rows) == 4
    assert {row.direction_key for row in rows} == {
        "polymarket-one_sx-two",
        "sx-one_polymarket-two",
    }
    assert {row.kickoff for row in rows} == {
        NOW + timedelta(hours=2),
        NOW + timedelta(hours=4),
    }
    assert all(row.total_capital == D("100.00") for row in rows)
    assert all(row.analysis_id == report.analysis_id for row in rows)
    assert all(row.classification == "profitable" for row in report.profitable)
    assert all(row.classification == "non_profitable" for row in report.non_profitable)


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
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert D("0.49") + D("0.50") < D("1")
    assert report.profitable == ()
    assert len(report.non_profitable) == 2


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
        sx_two=BookSide(
            platform="sx",
            outcome="Under",
            levels=(OrderBookLevel(D("0.50"), D("10")),),
            observed_at=NOW,
        ),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert report.profitable == ()
    assert {item.reason: item.count for item in report.excluded_summary} == {
        "insufficient_depth": 1
    }
    assert len(report.non_profitable) == 1


def test_monitor_hides_an_exactly_zero_profit_allocation():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.50"),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    zero_row = next(row for row in report.non_profitable if row.worst_profit == 0)
    assert zero_row.classification == "non_profitable"


def test_analysis_returns_each_non_profitable_direction_sorted_by_worst_profit():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.55"),
        polymarket_two=book("polymarket", "Under", "0.60"),
        sx_one=book("sx", "Over", "0.55"),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)
    rows = report.non_profitable

    assert len(rows) == 2
    assert rows[0].direction == "polymarket Over + sx Under"
    assert rows[0].worst_profit >= rows[1].worst_profit
    assert all(row.evidence.settlement_compatible is True for row in rows)


def test_void_policy_mismatch_can_be_profitable_with_an_explicit_warning():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        market_match=MarketMatch(
            polymarket=replace(item.market_match.polymarket, void_policy="split_0.5"),
            sx=replace(item.market_match.sx, void_policy="stake_refund"),
            settlement_compatible=False,
            settlement_warning=(
                "异常结算风险：Polymarket split_0.5；SX Bet stake_refund"
            ),
        ),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert len(report.profitable) == 1
    assert report.profitable[0].evidence.settlement_compatible is False
    assert "异常结算风险" in report.profitable[0].evidence.settlement_warning


def test_analysis_counts_each_direction_that_cannot_use_the_full_capital():
    low_depth = snapshot(kickoff=NOW + timedelta(hours=2))
    low_depth = replace(
        low_depth,
        polymarket_one=BookSide(
            platform="polymarket",
            outcome="Over",
            levels=(OrderBookLevel(D("0.60"), D("1")),),
            observed_at=NOW,
        ),
        polymarket_two=BookSide(
            platform="polymarket",
            outcome="Under",
            levels=(OrderBookLevel(D("0.60"), D("1")),),
            observed_at=NOW,
        ),
        sx_one=BookSide(
            platform="sx",
            outcome="Over",
            levels=(OrderBookLevel(D("0.60"), D("1")),),
            observed_at=NOW,
        ),
        sx_two=BookSide(
            platform="sx",
            outcome="Under",
            levels=(OrderBookLevel(D("0.60"), D("1")),),
            observed_at=NOW,
        ),
    )
    monitor = CrossMarketMonitor(FakeSource([low_depth]))
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert report.profitable == ()
    assert report.non_profitable == ()
    assert {item.reason: item.count for item in report.excluded_summary} == {
        "insufficient_depth": 2
    }


@pytest.mark.parametrize(
    "observed_at",
    (NOW - timedelta(minutes=30), NOW + timedelta(minutes=1)),
)
def test_analysis_treats_observed_time_as_audit_only(observed_at):
    monitor = CrossMarketMonitor(
        FakeSource([snapshot(kickoff=NOW + timedelta(hours=2), observed_at=observed_at)])
    )

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert len(report.profitable) == 1
    assert report.profitable[0].observed_at == observed_at


def test_analysis_does_not_filter_cross_platform_observation_skew():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.40", NOW - timedelta(minutes=5)),
        polymarket_two=book("polymarket", "Under", "0.60", NOW - timedelta(minutes=5)),
        sx_one=book("sx", "Over", "0.55", NOW + timedelta(minutes=1)),
        sx_two=book("sx", "Under", "0.50", NOW + timedelta(minutes=1)),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert len(report.profitable) == 1
    assert len(report.non_profitable) == 1


def test_failed_analysis_replaces_the_previous_rows_instead_of_restoring_them():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    completed = monitor.analyze(capital_usdc=D("100"), now=NOW)
    source.fail_fetch = True

    failed = monitor.analyze(capital_usdc=D("100"), now=NOW + timedelta(minutes=1))

    assert completed.profitable
    assert failed.status == "failed"
    assert failed.profitable == ()
    assert failed.non_profitable == ()
    assert "orderbook unavailable" in failed.errors[0]


def test_analysis_with_no_matching_markets_is_a_successful_empty_snapshot():
    monitor = CrossMarketMonitor(FakeSource([]))

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert report.status == "succeeded"
    assert report.profitable == ()
    assert report.non_profitable == ()


def test_analysis_uses_the_completion_clock_after_collection():
    completed_at = NOW + timedelta(seconds=7)
    monitor = CrossMarketMonitor(
        FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]),
        clock=lambda: completed_at,
    )

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert report.started_at == NOW
    assert report.completed_at == completed_at
    assert {
        row.analysis_completed_at for row in (*report.profitable, *report.non_profitable)
    } == {completed_at}


def test_analysis_completion_clock_runs_after_direction_optimization(monkeypatch):
    optimized = False
    original_optimize = monitor_module.optimize_binary_hedge

    def track_optimization(**kwargs):
        nonlocal optimized
        result = original_optimize(**kwargs)
        optimized = True
        return result

    monkeypatch.setattr(monitor_module, "optimize_binary_hedge", track_optimization)
    monitor = CrossMarketMonitor(
        FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]),
        clock=lambda: NOW + timedelta(seconds=7 if optimized else 1),
    )

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert report.completed_at == NOW + timedelta(seconds=7)


def test_start_analysis_clears_old_rows_and_deduplicates_running_work():
    source = BlockingSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    previous = monitor.analyze(capital_usdc=D("100"), now=NOW)
    source.block_fetch = True

    first = monitor.start_analysis(
        capital_usdc=D("200"),
        now=NOW + timedelta(minutes=1),
    )
    assert source.started.wait(timeout=1)
    second = monitor.start_analysis(
        capital_usdc=D("200"),
        now=NOW + timedelta(minutes=1),
    )
    running = monitor.report()

    assert previous.profitable
    assert first.result == "started"
    assert second.result == "already_running"
    assert second.analysis_id == first.analysis_id
    assert running.status == "running"
    assert running.capital_usdc == D("200.00")
    assert running.profitable == ()
    assert running.non_profitable == ()

    source.release.set()
    assert monitor.wait_for_analysis(timeout=2)
    completed = monitor.report()
    assert completed.status == "succeeded"
    assert completed.analysis_id == first.analysis_id


def test_failed_async_analysis_does_not_restore_the_previous_snapshot():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    previous = monitor.analyze(capital_usdc=D("100"), now=NOW)
    source.fail_fetch = True

    started = monitor.start_analysis(
        capital_usdc=D("100"),
        now=NOW + timedelta(minutes=1),
    )

    assert started.result == "started"
    assert monitor.wait_for_analysis(timeout=2)
    failed = monitor.report()
    assert previous.profitable
    assert failed.status == "failed"
    assert failed.profitable == ()
    assert failed.non_profitable == ()
    assert "orderbook unavailable" in failed.errors[0]


def test_health_summarizes_in_memory_strict_match_rejection_reasons():
    source = FakeSource([])
    source.rejections = (
        MatchRejection("one", "no_strict_market_match"),
        MatchRejection("two", "no_strict_market_match"),
        MatchRejection("three", "ambiguous_event_match"),
    )
    monitor = CrossMarketMonitor(source)

    report = monitor.analyze(capital_usdc=D("100"), now=NOW)

    assert {item.reason: item.count for item in report.excluded_summary} == {
        "ambiguous_event_match": 1,
        "no_strict_market_match": 2,
    }


def test_monitor_detail_can_recalculate_a_manual_ratio():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)
    opportunity = report.profitable[0]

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


def test_monitor_detail_stays_bound_to_the_completed_analysis_snapshot():
    kickoff = NOW + timedelta(seconds=30)
    source = FakeSource([snapshot(kickoff=kickoff)])
    monitor = CrossMarketMonitor(source)
    report = monitor.analyze(capital_usdc=D("100"), now=NOW)
    opportunity = report.profitable[0]

    detail = monitor.detail(
        opportunity.opportunity_id,
        capital_usdc=D("100"),
        now=kickoff,
    )

    assert detail is not None
    assert detail.analysis_id == report.analysis_id


def test_report_hides_rows_when_requested_capital_does_not_match_the_snapshot():
    monitor = CrossMarketMonitor(FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]))
    completed = monitor.analyze(capital_usdc=D("100"), now=NOW)

    mismatched = monitor.report(capital_usdc=D("200"))

    assert completed.profitable
    assert mismatched.capital_mismatch is True
    assert mismatched.profitable == ()
    assert mismatched.non_profitable == ()
    assert mismatched.analysis_id == completed.analysis_id


def test_official_source_keeps_actual_request_completion_times_as_audit_data():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    poly_market = item.market_match.polymarket
    sx_market = replace(
        item.market_match.sx,
        outcome_one_ref="sx-market:one",
        outcome_two_ref="sx-market:two",
    )
    discovered = DiscoveredMarket(
        item.event_match,
        MarketMatch(poly_market, sx_market),
    )

    from threading import local

    observed = local()

    class Clob:
        def get_order_books(self, _token_ids):
            observed.value = NOW - timedelta(minutes=30)
            return {
                "poly-over": {"asks": [{"price": "0.40", "size": "1000"}]},
                "poly-under": {"asks": [{"price": "0.60", "size": "1000"}]},
            }

        def get_clob_market_info(self, _condition_id):
            return {
                "t": [
                    {"t": "poly-over", "o": "Over"},
                    {"t": "poly-under", "o": "Under"},
                ],
                "fd": {"r": "0.05"},
            }

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, _market_hashes, *, usdc_address):
            assert usdc_address == "0x-usdc"
            observed.value = NOW + timedelta(minutes=1)
            return [
                {
                    "marketHash": "sx-market",
                    "totalBetSize": "1000000000",
                    "fillAmount": "0",
                    "pendingFillAmount": "0",
                    "percentageOdds": "50000000000000000000",
                    "isMakerBettingOutcomeOne": False,
                    "baseToken": "0x-usdc",
                    "orderStatus": "ACTIVE",
                },
                {
                    "marketHash": "sx-market",
                    "totalBetSize": "1000000000",
                    "fillAmount": "0",
                    "pendingFillAmount": "0",
                    "percentageOdds": "50000000000000000000",
                    "isMakerBettingOutcomeOne": True,
                    "baseToken": "0x-usdc",
                    "orderStatus": "ACTIVE",
                },
            ]

    source = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: observed.value,
    )
    result = source.fetch(
        DiscoverySnapshot(
            items=(discovered,),
        ),
        now=NOW,
    )

    assert len(result.items) == 1
    assert result.items[0].polymarket_one.observed_at == NOW - timedelta(minutes=30)
    assert result.items[0].sx_one.observed_at == NOW + timedelta(minutes=1)
    assert result.errors == ()


def test_official_source_keeps_valid_markets_when_one_market_info_request_fails():
    first = snapshot(kickoff=NOW + timedelta(hours=2))
    second = snapshot(kickoff=NOW + timedelta(hours=3))
    second_poly = replace(
        second.market_match.polymarket,
        market_id="poly-market-failed",
        condition_id="condition-failed",
    )
    discovery = DiscoverySnapshot(
        items=(
            DiscoveredMarket(first.event_match, first.market_match),
            DiscoveredMarket(
                second.event_match,
                MarketMatch(second_poly, second.market_match.sx),
            ),
        )
    )

    class Clob:
        def get_order_books(self, _token_ids):
            return {
                "poly-over": {"asks": [{"price": "0.40", "size": "1000"}]},
                "poly-under": {"asks": [{"price": "0.60", "size": "1000"}]},
            }

        def get_clob_market_info(self, condition_id):
            if condition_id == "condition-failed":
                raise RuntimeError("fee unavailable")
            return {
                "t": [
                    {"t": "poly-over", "o": "Over"},
                    {"t": "poly-under", "o": "Under"},
                ],
                "fd": {"r": "0.05"},
            }

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, _market_hashes, *, usdc_address):
            return []

    source = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: NOW,
    )

    result = source.fetch(discovery, now=NOW)

    assert len(result.items) == 1
    assert result.items[0].market_match.polymarket.market_id == "poly-market"
    assert result.rejections == (
        MatchRejection(
            source_id="poly-market-failed",
            reason="market_response_error",
            details="RuntimeError: fee unavailable",
        ),
    )


def test_official_source_keeps_valid_market_when_one_clob_book_request_fails():
    discovery = two_market_discovery()

    class Clob:
        def get_order_books(self, token_ids):
            if "poly-failed-over" in token_ids:
                raise RuntimeError("CLOB batch unavailable")
            return {
                token_id: {"asks": [{"price": "0.50", "size": "1000"}]}
                for token_id in token_ids
            }

        def get_clob_market_info(self, condition_id):
            failed = condition_id == "condition-failed"
            prefix = "poly-failed" if failed else "poly"
            return {
                "t": [
                    {"t": f"{prefix}-over", "o": "Over"},
                    {"t": f"{prefix}-under", "o": "Under"},
                ],
                "fd": {"r": "0.05"},
            }

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, _market_hashes, *, usdc_address):
            return []

    result = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: NOW,
    ).fetch(discovery, now=NOW)

    assert [item.market_match.polymarket.market_id for item in result.items] == [
        "poly-market"
    ]
    assert [(item.source_id, item.reason) for item in result.rejections] == [
        ("poly-market-failed", "market_response_error")
    ]


def test_official_source_keeps_valid_market_when_one_sx_order_request_fails():
    discovery = two_market_discovery()

    class Clob:
        def get_order_books(self, token_ids):
            return {
                token_id: {"asks": [{"price": "0.50", "size": "1000"}]}
                for token_id in token_ids
            }

        def get_clob_market_info(self, condition_id):
            failed = condition_id == "condition-failed"
            prefix = "poly-failed" if failed else "poly"
            return {
                "t": [
                    {"t": f"{prefix}-over", "o": "Over"},
                    {"t": f"{prefix}-under", "o": "Under"},
                ],
                "fd": {"r": "0.05"},
            }

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, market_hashes, *, usdc_address):
            if "sx-market-failed" in market_hashes:
                raise RuntimeError("SX page unavailable")
            return []

    result = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: NOW,
    ).fetch(discovery, now=NOW)

    assert [item.market_match.sx.market_id for item in result.items] == ["sx-market"]
    assert [(item.source_id, item.reason) for item in result.rejections] == [
        ("sx-market-failed", "market_response_error")
    ]


def test_official_source_keeps_valid_market_when_one_sx_order_is_malformed():
    discovery = two_market_discovery()

    class Clob:
        def get_order_books(self, token_ids):
            return {
                token_id: {"asks": [{"price": "0.50", "size": "1000"}]}
                for token_id in token_ids
            }

        def get_clob_market_info(self, condition_id):
            failed = condition_id == "condition-failed"
            prefix = "poly-failed" if failed else "poly"
            return {
                "t": [
                    {"t": f"{prefix}-over", "o": "Over"},
                    {"t": f"{prefix}-under", "o": "Under"},
                ],
                "fd": {"r": "0.05"},
            }

    class Sx:
        def get_usdc_address(self):
            return "0x-usdc"

        def get_orders(self, market_hashes, *, usdc_address):
            if market_hashes == ["sx-market-failed"]:
                return [
                    {
                        "marketHash": "sx-market-failed",
                        "baseToken": usdc_address,
                        "orderStatus": "ACTIVE",
                        "percentageOdds": "not-a-decimal",
                    }
                ]
            return []

    result = OfficialCrossMarketSource(
        clob_client=Clob(),
        sx_client=Sx(),
        clock=lambda: NOW,
    ).fetch(discovery, now=NOW)

    assert [item.market_match.sx.market_id for item in result.items] == ["sx-market"]
    assert [(item.source_id, item.reason) for item in result.rejections] == [
        ("sx-market-failed", "invalid_market_response")
    ]


def test_official_source_discovers_void_mismatch_for_normal_settlement_comparison():
    from test_cross_market_discovery import polymarket_event

    class Gamma:
        def list_events_by_tag(self, _tag, *, start_time_min, start_time_max):
            assert start_time_min == NOW
            assert start_time_max == NOW + timedelta(hours=24)
            return [polymarket_event()]

    class Sx:
        def list_active_football_markets(self, *, start_time, end_time):
            assert start_time == NOW
            assert end_time == NOW + timedelta(hours=24)
            return [
                {
                    "status": "ACTIVE",
                    "sportXeventId": "L1",
                    "sportId": 5,
                    "gameTime": int((NOW + timedelta(hours=3)).timestamp()),
                    "teamOneName": "Dinamo Zagreb",
                    "teamTwoName": "Thun",
                    "leagueLabel": "UEFA Champions League",
                    "outcomeVoidName": "NO_GAME_OR_EVEN",
                    "marketHash": "sx-total",
                    "type": 2,
                    "line": 2.5,
                    "outcomeOneName": "Over 2.5",
                    "outcomeTwoName": "Under 2.5",
                }
            ]

    source = OfficialCrossMarketSource(gamma_client=Gamma(), sx_client=Sx())

    result = source.discover(now=NOW, end_time=NOW + timedelta(hours=24))

    assert len(result.items) == 1
    assert result.items[0].market_match.settlement_compatible is False
    assert result.items[0].market_match.polymarket.market_id == "poly-total"
    assert result.items[0].market_match.sx.market_id == "sx-total"
    assert all(rejection.reason != "no_strict_market_match" for rejection in result.rejections)


def test_official_source_rejects_void_agnostic_market_ambiguity(monkeypatch):
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    poly = item.market_match.polymarket
    exact_sx = item.market_match.sx
    other_sx = replace(
        exact_sx,
        market_id="sx-market-other-void",
        outcome_one_ref="sx-market-other-void:one",
        outcome_two_ref="sx-market-other-void:two",
        void_policy="stake_refund",
    )
    monkeypatch.setattr(
        source_module,
        "parse_polymarket_catalog",
        lambda *_args, **_kwargs: PlatformCatalog(
            events=(item.event_match.polymarket,),
            markets=(poly,),
            rejections=(),
        ),
    )
    monkeypatch.setattr(
        source_module,
        "parse_sx_catalog",
        lambda *_args, **_kwargs: PlatformCatalog(
            events=(item.event_match.sx,),
            markets=(exact_sx, other_sx),
            rejections=(),
        ),
    )

    class Gamma:
        def list_events_by_tag(self, *_args, **_kwargs):
            return []

    class Sx:
        def list_active_football_markets(self, **_kwargs):
            return []

    result = OfficialCrossMarketSource(gamma_client=Gamma(), sx_client=Sx()).discover(
        now=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert result.items == ()
    assert [(item.source_id, item.reason) for item in result.rejections] == [
        (poly.market_id, "ambiguous_normal_settlement_match")
    ]
