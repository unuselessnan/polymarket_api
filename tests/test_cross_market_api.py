from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from test_cross_market_monitor import NOW, BlockingSource, FakeSource, book, snapshot

from polymarket_dashboard.cross_market.models import MatchRejection, OrderBookLevel
from polymarket_dashboard.cross_market.monitor import (
    CrossMarketMonitor,
    FetchSnapshot,
)
from polymarket_dashboard.cross_market.server import create_app


def test_app_startup_stays_idle_until_an_analysis_is_requested():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        health = client.get("/health")

    assert health.status_code == 200
    assert health.json()["analysis_status"] == "idle"
    assert source.discover_calls == 0
    assert source.fetch_calls == 0


def test_analysis_and_refresh_endpoints_share_one_async_start():
    source = BlockingSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    source.block_fetch = True
    monitor = CrossMarketMonitor(source)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        first = client.post("/api/v1/analysis", params={"capital_usdc": "100"})
        assert source.started.wait(timeout=1)
        second = client.post(
            "/api/v1/refresh",
            params={"capital_usdc": "100", "trigger": "manual"},
        )
        running = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})

        assert first.status_code == 200
        assert first.json()["result"] == "started"
        assert second.json()["result"] == "already_running"
        assert second.json()["analysis_id"] == first.json()["analysis_id"]
        assert running.json()["status"] == "running"
        assert running.json()["profitable"] == []
        assert running.json()["non_profitable"] == []

        source.release.set()
        assert monitor.wait_for_analysis(timeout=2)


def test_list_api_serializes_one_atomic_analysis_and_compatibility_views():
    monitor = CrossMarketMonitor(FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]))
    completed = monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        response = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "succeeded"
    assert payload["analysis_id"] == completed.analysis_id
    assert payload["capital_usdc"] == "100.00"
    assert len(payload["profitable"]) == 1
    assert len(payload["non_profitable"]) == 1
    assert payload["opportunities"] == payload["profitable"]
    assert payload["comparisons"] == payload["non_profitable"]
    assert {
        row["analysis_id"] for row in [*payload["profitable"], *payload["non_profitable"]]
    } == {payload["analysis_id"]}
    assert {
        row["analysis_completed_at"]
        for row in [*payload["profitable"], *payload["non_profitable"]]
    } == {payload["completed_at"]}


def test_list_api_hides_snapshot_rows_when_capital_does_not_match():
    monitor = CrossMarketMonitor(FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]))
    monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        response = client.get("/api/v1/opportunities", params={"capital_usdc": "200"})

    assert response.status_code == 200
    assert response.json()["capital_mismatch"] is True
    assert response.json()["profitable"] == []
    assert response.json()["non_profitable"] == []
    assert response.json()["opportunities"] == []
    assert response.json()["comparisons"] == []


def test_api_exposes_manual_detail_from_the_current_analysis_snapshot():
    monitor = CrossMarketMonitor(FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]))
    report = monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    opportunity = report.profitable[0]
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        detail = client.get(
            f"/api/v1/opportunities/{opportunity.opportunity_id}",
            params={"capital_usdc": "100", "yes_stake_usdc": "60"},
        )
        mismatched = client.get(
            f"/api/v1/opportunities/{opportunity.opportunity_id}",
            params={"capital_usdc": "200"},
        )

    assert detail.status_code == 200
    assert detail.json()["analysis_id"] == report.analysis_id
    assert detail.json()["yes_leg"]["stake"] == "60.00"
    assert detail.json()["no_leg"]["stake"] == "40.00"
    assert mismatched.status_code == 409


def test_api_returns_422_for_known_opportunity_with_unfillable_manual_split():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=replace(
            item.polymarket_one,
            levels=(OrderBookLevel(Decimal("0.40"), Decimal("150")),),
        ),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    opportunity = next(
        row for row in report.profitable if row.direction_key == "polymarket-one_sx-two"
    )
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        response = client.get(
            f"/api/v1/opportunities/{opportunity.opportunity_id}",
            params={"capital_usdc": "100", "yes_stake_usdc": "99.99"},
        )

    assert response.status_code == 422
    assert "fully executable" in response.json()["detail"]


def test_partial_market_failure_is_a_successful_analysis_with_exclusions():
    item = snapshot(kickoff=NOW + timedelta(hours=2))

    class PartialSource(FakeSource):
        def fetch(self, discovery, *, now):
            self.fetch_calls += 1
            return FetchSnapshot(
                items=self.items,
                errors=("one market failed",),
                rejections=(
                    MatchRejection("failed-market", "market_response_error", "HTTP 503"),
                ),
            )

    monitor = CrossMarketMonitor(PartialSource([item]))
    monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        response = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})

    assert response.json()["status"] == "succeeded"
    assert response.json()["excluded_summary"] == [
        {"reason": "market_response_error", "count": 1}
    ]
    assert response.json()["errors"] == ["one market failed"]


def test_api_exposes_failed_and_empty_analyses_without_old_rows():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    source.fail_fetch = True
    monitor.analyze(capital_usdc=Decimal("100"), now=NOW + timedelta(minutes=1))
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        failed = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})

    assert failed.json()["status"] == "failed"
    assert failed.json()["profitable"] == []
    assert failed.json()["non_profitable"] == []
    assert "orderbook unavailable" in failed.json()["errors"][0]

    empty_monitor = CrossMarketMonitor(FakeSource([]))
    empty_monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    empty_app = create_app(empty_monitor, clock=lambda: NOW)
    with TestClient(empty_app) as client:
        empty = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})

    assert empty.json()["status"] == "succeeded"
    assert empty.json()["profitable"] == []
    assert empty.json()["non_profitable"] == []


def test_api_rejects_invalid_capital_and_unknown_opportunity():
    monitor = CrossMarketMonitor(FakeSource([]))
    monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        invalid = client.post("/api/v1/analysis", params={"capital_usdc": "0"})
        missing = client.get("/api/v1/opportunities/not-found")

    assert invalid.status_code == 422
    assert missing.status_code == 404


def test_non_profitable_direction_detail_remains_available():
    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.55"),
        polymarket_two=book("polymarket", "Under", "0.60"),
        sx_one=book("sx", "Over", "0.55"),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    report = monitor.analyze(capital_usdc=Decimal("100"), now=NOW)
    app = create_app(monitor, clock=lambda: NOW)

    with TestClient(app) as client:
        detail = client.get(
            f"/api/v1/opportunities/{report.non_profitable[0].opportunity_id}",
            params={"capital_usdc": "100"},
        )

    assert detail.status_code == 200
    assert Decimal(detail.json()["worst_profit"]) <= 0
