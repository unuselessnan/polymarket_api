from datetime import UTC, datetime, timedelta
from decimal import Decimal

from polymarket_dashboard.cross_market.matching import (
    match_events,
    match_markets,
    match_markets_for_normal_settlement,
    normalize_team_name,
)
from polymarket_dashboard.cross_market.models import CanonicalEvent, CanonicalMarket, MarketKind

KICKOFF = datetime(2026, 7, 22, 18, 0, tzinfo=UTC)


def event(
    platform: str,
    event_id: str,
    home: str,
    away: str,
    *,
    minutes: int = 0,
) -> CanonicalEvent:
    return CanonicalEvent(
        platform=platform,
        event_id=event_id,
        title=f"{home} vs. {away}",
        home_team=home,
        away_team=away,
        home_aliases=(home,),
        away_aliases=(away,),
        league="UEFA Champions League",
        kickoff=KICKOFF + timedelta(minutes=minutes),
        market_url=f"https://example.test/{event_id}",
    )


def market(
    platform: str,
    market_id: str,
    *,
    kind: MarketKind = MarketKind.TOTALS,
    proposition: str = "total",
    line: str | None = "2.5",
    void_policy: str = "refund",
) -> CanonicalMarket:
    return CanonicalMarket(
        platform=platform,
        market_id=market_id,
        event_id=f"{platform}-event",
        kind=kind,
        proposition=proposition,
        line=Decimal(line) if line is not None else None,
        outcome_one="Yes",
        outcome_two="No",
        outcome_one_ref=f"{market_id}:yes",
        outcome_two_ref=f"{market_id}:no",
        market_url=f"https://example.test/{market_id}",
        settlement_scope="regulation",
        void_policy=void_policy,
    )


def test_team_normalization_removes_common_club_prefixes_and_diacritics():
    assert normalize_team_name("GNK Dinamo Zagreb") == normalize_team_name("Dinamo Zagreb FC")
    assert normalize_team_name("Bodø/Glimt") == normalize_team_name("Bodo Glimt")


def test_event_match_accepts_aliases_and_kickoff_within_ten_minutes():
    poly = event("polymarket", "poly", "GNK Dinamo Zagreb", "FC Thun")
    sx = event("sx", "sx", "Dinamo Zagreb", "Thun", minutes=8)

    result = match_events([poly], [sx])

    assert [(item.polymarket.event_id, item.sx.event_id) for item in result.matches] == [
        ("poly", "sx")
    ]
    assert result.rejections == ()


def test_event_match_rejects_reversed_teams_and_ambiguous_candidates():
    poly = event("polymarket", "poly", "Team Alpha", "Team Beta")
    reversed_sx = event("sx", "reversed", "Team Beta", "Team Alpha")
    duplicate_one = event("sx", "one", "Team Alpha", "Team Beta")
    duplicate_two = event("sx", "two", "Team Alpha FC", "Team Beta FC", minutes=1)

    reversed_result = match_events([poly], [reversed_sx])
    ambiguous_result = match_events([poly], [duplicate_one, duplicate_two])

    assert reversed_result.matches == ()
    assert reversed_result.rejections[0].reason == "no_strict_event_match"
    assert ambiguous_result.matches == ()
    assert ambiguous_result.rejections[0].reason == "ambiguous_event_match"


def test_event_match_is_one_to_one_in_both_directions():
    first = event("polymarket", "poly-one", "Team Alpha", "Team Beta")
    second = event("polymarket", "poly-two", "Team Alpha FC", "Team Beta FC")
    sx = event("sx", "sx", "Team Alpha", "Team Beta")

    result = match_events([first, second], [sx])

    assert result.matches == ()
    assert {item.reason for item in result.rejections} == {"ambiguous_event_match"}


def test_market_match_requires_type_line_scope_and_void_policy_to_be_equal():
    poly = market("polymarket", "poly")
    exact = market("sx", "sx")
    wrong_line = market("sx", "wrong-line", line="3.5")
    wrong_void = market("sx", "wrong-void", void_policy="no")

    matched = match_markets([poly], [exact])
    rejected = match_markets([poly], [wrong_line, wrong_void])

    assert [(item.polymarket.market_id, item.sx.market_id) for item in matched.matches] == [
        ("poly", "sx")
    ]
    assert rejected.matches == ()
    assert {item.reason for item in rejected.rejections} == {"no_strict_market_match"}


def test_market_match_rejects_moneyline_when_cancellation_cashflows_differ():
    poly = market(
        "polymarket",
        "poly",
        kind=MarketKind.MONEYLINE,
        proposition="home_win",
        line=None,
        void_policy="no",
    )
    sx = market(
        "sx",
        "sx",
        kind=MarketKind.MONEYLINE,
        proposition="home_win",
        line=None,
        void_policy="refund",
    )

    result = match_markets([poly], [sx])

    assert result.matches == ()
    assert result.rejections[0].reason == "no_strict_market_match"


def test_normal_settlement_match_allows_only_void_policy_to_differ():
    poly = market("polymarket", "poly", void_policy="split_0.5")
    sx = market("sx", "sx", void_policy="stake_refund")
    wrong_line = market("sx", "wrong-line", line="3.5", void_policy="stake_refund")

    matched = match_markets_for_normal_settlement([poly], [sx])
    rejected = match_markets_for_normal_settlement([poly], [wrong_line])

    assert [(item.polymarket.market_id, item.sx.market_id) for item in matched.matches] == [
        ("poly", "sx")
    ]
    assert matched.matches[0].settlement_compatible is False
    assert "split_0.5" in matched.matches[0].settlement_warning
    assert "stake_refund" in matched.matches[0].settlement_warning
    assert rejected.matches == ()
    assert rejected.rejections[0].reason == "no_normal_settlement_match"


def test_normal_settlement_match_still_requires_a_unique_candidate():
    poly = market("polymarket", "poly", void_policy="split_0.5")
    sx_one = market("sx", "sx-one", void_policy="stake_refund")
    sx_two = market("sx", "sx-two", void_policy="another_refund_rule")

    result = match_markets_for_normal_settlement([poly], [sx_one, sx_two])

    assert result.matches == ()
    assert result.rejections[0].reason == "ambiguous_normal_settlement_match"


def test_market_match_is_one_to_one_in_both_directions():
    poly_one = market("polymarket", "poly-one")
    poly_two = market("polymarket", "poly-two")
    sx = market("sx", "sx")

    result = match_markets([poly_one, poly_two], [sx])

    assert result.matches == ()
    assert {item.reason for item in result.rejections} == {"ambiguous_market_match"}
