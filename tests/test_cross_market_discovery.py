from datetime import UTC, datetime, timedelta
from decimal import Decimal

from polymarket_dashboard.cross_market.discovery import (
    parse_polymarket_catalog,
    parse_sx_catalog,
)
from polymarket_dashboard.cross_market.models import MarketKind

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)


def polymarket_event(*, started: bool = False) -> dict:
    kickoff = NOW - timedelta(minutes=1) if started else NOW + timedelta(hours=3)
    description = (
        'This market will resolve to "Over" when at least 3 goals are scored. '
        "If the game is canceled entirely, this market will resolve 50–50. "
        "This market refers only to the outcome within the first 90 minutes of regular play "
        "plus stoppage time."
    )
    return {
        "id": "poly-event",
        "gameId": "game-1",
        "title": "GNK Dinamo Zagreb vs. FC Thun - More Markets",
        "slug": "dinamo-thun-more-markets",
        "startTime": kickoff.isoformat(),
        "closed": False,
        "ended": False,
        "live": False,
        "series": [{"title": "UEFA Champions League"}],
        "teams": [
            {"name": "GNK Dinamo Zagreb", "alias": "Dinamo Zagreb", "ordering": "home"},
            {"name": "FC Thun", "alias": "Thun", "ordering": "away"},
        ],
        "markets": [
            {
                "id": "poly-total",
                "conditionId": "condition-total",
                "slug": "total-2-5",
                "sportsMarketType": "totals",
                "line": 2.5,
                "outcomes": '["Under", "Over"]',
                "clobTokenIds": '["under-token", "over-token"]',
                "description": description,
                "active": True,
                "closed": False,
                "acceptingOrders": True,
                "enableOrderBook": True,
            },
            {
                "id": "poly-home",
                "conditionId": "condition-home",
                "slug": "home-win",
                "sportsMarketType": "moneyline",
                "outcomes": '["Yes", "No"]',
                "clobTokenIds": '["home-yes", "home-no"]',
                "description": (
                    'If Dinamo wins this resolves to "Yes". If canceled, this market will '
                    'resolve "No". This market refers only to the outcome within the first '
                    "90 minutes of regular play plus stoppage time."
                ),
                "marketMetadata": {"opticOddsSelectionLine": "home"},
                "active": True,
                "closed": False,
                "acceptingOrders": True,
                "enableOrderBook": True,
            },
        ],
    }


def test_polymarket_catalog_groups_official_tokens_and_normalizes_outcome_order():
    catalog = parse_polymarket_catalog(
        [polymarket_event()],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert len(catalog.events) == 1
    assert catalog.events[0].home_aliases == ("GNK Dinamo Zagreb", "Dinamo Zagreb")
    total = next(item for item in catalog.markets if item.kind is MarketKind.TOTALS)
    assert total.outcome_one == "Over"
    assert total.outcome_one_ref == "over-token"
    assert total.outcome_two_ref == "under-token"
    assert total.line == Decimal("2.5")
    assert total.void_policy == "split_0.5"
    home = next(item for item in catalog.markets if item.kind is MarketKind.MONEYLINE)
    assert home.proposition == "home_win"
    assert home.void_policy == "no"


def test_polymarket_catalog_excludes_started_events():
    catalog = parse_polymarket_catalog(
        [polymarket_event(started=True)],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert catalog.events == ()
    assert catalog.markets == ()
    assert catalog.rejections[0].reason == "outside_upcoming_window"


def test_sx_catalog_parses_binary_moneyline_totals_and_home_spread():
    base = {
        "status": "ACTIVE",
        "sportXeventId": "L1",
        "sportId": 5,
        "gameTime": int((NOW + timedelta(hours=3)).timestamp()),
        "teamOneName": "Dinamo Zagreb",
        "teamTwoName": "Thun",
        "leagueLabel": "UEFA Champions League",
        "outcomeVoidName": "NO_GAME_OR_EVEN",
    }
    catalog = parse_sx_catalog(
        [
            {
                **base,
                "marketHash": "sx-home",
                "type": 1,
                "outcomeOneName": "Dinamo Zagreb",
                "outcomeTwoName": "Not Dinamo Zagreb",
            },
            {
                **base,
                "marketHash": "sx-total",
                "type": 2,
                "line": 2.5,
                "outcomeOneName": "Over 2.5",
                "outcomeTwoName": "Under 2.5",
            },
            {
                **base,
                "marketHash": "sx-spread",
                "type": 3,
                "line": -0.5,
                "outcomeOneName": "Dinamo Zagreb -0.5",
                "outcomeTwoName": "Thun +0.5",
            },
            {
                **base,
                "marketHash": "sx-total-reversed",
                "type": 2,
                "line": 3.5,
                "outcomeOneName": "Under 3.5",
                "outcomeTwoName": "Over 3.5",
            },
        ],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert len(catalog.events) == 1
    by_id = {item.market_id: item for item in catalog.markets}
    assert by_id["sx-home"].proposition == "home_win"
    assert by_id["sx-total"].kind is MarketKind.TOTALS
    assert by_id["sx-total"].line == Decimal("2.5")
    assert by_id["sx-total-reversed"].outcome_one == "Over 3.5"
    assert by_id["sx-total-reversed"].outcome_one_ref == "sx-total-reversed:two"
    assert by_id["sx-total-reversed"].outcome_two_ref == "sx-total-reversed:one"
    assert by_id["sx-spread"].kind is MarketKind.SPREADS
    assert by_id["sx-spread"].proposition == "home_spread"
    assert by_id["sx-spread"].line == Decimal("-0.5")
    assert catalog.events[0].market_url == "https://sx.bet/soccer/uefa-champions-league"
    assert by_id["sx-home"].market_url == (
        "https://sx.bet/soccer/uefa-champions-league/1X2/"
        "L1/TEAM_ONE_1X2/sx-home"
    )
    assert by_id["sx-total"].market_url == (
        "https://sx.bet/soccer/uefa-champions-league/game-lines/"
        "L1/OVER_UNDER/sx-total"
    )
    assert by_id["sx-spread"].market_url == (
        "https://sx.bet/soccer/uefa-champions-league/game-lines/"
        "L1/SPREAD/sx-spread"
    )
    assert all(item.void_policy == "stake_refund" for item in catalog.markets)


def test_sx_catalog_builds_all_1x2_website_routes():
    base = {
        "status": "ACTIVE",
        "sportXeventId": "L2",
        "sportId": 5,
        "gameTime": int((NOW + timedelta(hours=4)).timestamp()),
        "teamOneName": "Austria Wien",
        "teamTwoName": "Rapid Wien",
        "leagueLabel": "Bundesliga Österreich",
        "outcomeVoidName": "NO_GAME",
        "type": 1,
    }
    catalog = parse_sx_catalog(
        [
            {
                **base,
                "marketHash": "sx-home",
                "outcomeOneName": "Austria Wien",
                "outcomeTwoName": "Not Austria Wien",
            },
            {
                **base,
                "marketHash": "sx-draw",
                "outcomeOneName": "Tie",
                "outcomeTwoName": "Not tie",
            },
            {
                **base,
                "marketHash": "sx-away",
                "outcomeOneName": "Rapid Wien",
                "outcomeTwoName": "Not Rapid Wien",
            },
        ],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    urls = {market.proposition: market.market_url for market in catalog.markets}
    prefix = "https://sx.bet/soccer/bundesliga-%C3%B6sterreich/1X2/L2"
    assert urls == {
        "home_win": f"{prefix}/TEAM_ONE_1X2/sx-home",
        "draw": f"{prefix}/TIE_1X2/sx-draw",
        "away_win": f"{prefix}/TEAM_TWO_1X2/sx-away",
    }


def test_sx_catalog_preserves_distinct_duplicate_lines_for_ambiguity_rejection():
    base = {
        "status": "ACTIVE",
        "sportXeventId": "L1",
        "sportId": 5,
        "gameTime": int((NOW + timedelta(hours=3)).timestamp()),
        "teamOneName": "Dinamo Zagreb",
        "teamTwoName": "Thun",
        "leagueLabel": "UEFA Champions League",
        "outcomeVoidName": "NO_GAME_OR_EVEN",
        "type": 2,
        "line": 2.5,
        "outcomeOneName": "Over 2.5",
        "outcomeTwoName": "Under 2.5",
    }

    catalog = parse_sx_catalog(
        [
            {**base, "marketHash": "first"},
            {**base, "marketHash": "second"},
        ],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    assert {market.market_id for market in catalog.markets} == {"first", "second"}
