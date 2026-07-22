from datetime import timedelta

from fastapi.testclient import TestClient
from test_cross_market_monitor import NOW, FakeSource, snapshot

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
