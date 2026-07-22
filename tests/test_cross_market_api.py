from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from test_cross_market_monitor import NOW, FakeSource, book, snapshot

from polymarket_dashboard.cross_market.server import create_app


def test_read_only_api_exposes_health_opportunities_and_manual_detail():
    from polymarket_dashboard.cross_market.monitor import CrossMarketMonitor

    monitor = CrossMarketMonitor(FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))]))
    monitor.refresh(now=NOW)
    app = create_app(monitor, start_background=False, clock=lambda: NOW)

    with TestClient(app) as client:
        health = client.get("/health")
        opportunities = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})
        opportunity = opportunities.json()["opportunities"][0]
        detail = client.get(
            f"/api/v1/opportunities/{opportunity['opportunity_id']}",
            params={"capital_usdc": "100", "yes_stake_usdc": "60"},
        )

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert opportunities.status_code == 200
    assert opportunities.json()["capital_usdc"] == "100.00"
    assert detail.status_code == 200
    assert detail.json()["yes_leg"]["stake"] == "60.00"
    assert detail.json()["yes_leg"]["fills"] == [
        {
            "price": "0.40",
            "shares": "150",
            "cost": "60.00",
            "fee": "0",
        }
    ]
    assert detail.json()["outcome_profits"] == [
        {"outcome": "Over", "profit": "50.00"},
        {"outcome": "Under", "profit": "-20.00"},
    ]
    assert detail.json()["fee_assumptions"] == [
        "Polymarket fee rate is read from official CLOB market info",
        "SX Bet single-market fee is assumed to be 0",
    ]


def test_api_rejects_invalid_capital_and_unknown_opportunity():
    from polymarket_dashboard.cross_market.monitor import CrossMarketMonitor

    monitor = CrossMarketMonitor(FakeSource([]))
    monitor.refresh(now=NOW)
    app = create_app(monitor, start_background=False, clock=lambda: NOW)

    with TestClient(app) as client:
        invalid = client.get("/api/v1/opportunities", params={"capital_usdc": "0"})
        missing = client.get("/api/v1/opportunities/not-found")

    assert invalid.status_code == 422
    assert missing.status_code == 404


def test_api_exposes_best_non_profitable_comparisons_and_their_detail():
    from polymarket_dashboard.cross_market.monitor import CrossMarketMonitor

    item = snapshot(kickoff=NOW + timedelta(hours=2))
    item = replace(
        item,
        polymarket_one=book("polymarket", "Over", "0.55"),
        polymarket_two=book("polymarket", "Under", "0.60"),
        sx_one=book("sx", "Over", "0.55"),
        sx_two=book("sx", "Under", "0.50"),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW)
    app = create_app(monitor, start_background=False, clock=lambda: NOW)

    with TestClient(app) as client:
        response = client.get("/api/v1/opportunities", params={"capital_usdc": "100"})
        comparison = response.json()["comparisons"][0]
        detail = client.get(
            f"/api/v1/opportunities/{comparison['opportunity_id']}",
            params={"capital_usdc": "100"},
        )

    assert response.status_code == 200
    assert response.json()["opportunities"] == []
    assert Decimal(comparison["worst_profit"]) < 0
    assert detail.status_code == 200
