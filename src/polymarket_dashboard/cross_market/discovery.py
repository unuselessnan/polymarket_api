"""Normalize official Polymarket and SX Bet market metadata."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

from .matching import normalize_team_name
from .models import (
    CanonicalEvent,
    CanonicalMarket,
    MarketKind,
    MatchRejection,
    PlatformCatalog,
)


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _array(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = json.loads(value)
    return tuple(str(item) for item in (value or ()))


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _poly_scope(description: str) -> str:
    text = description.casefold()
    required = "first 90 minutes of regular play plus stoppage time"
    return "regulation" if required in text else "unknown"


def _poly_void_policy(description: str) -> str:
    text = description.casefold()
    if "resolve 50" in text or "resolve to 50" in text:
        return "split_0.5"
    canceled = text[text.find("cancel") :] if "cancel" in text else ""
    for outcome in ("yes", "no"):
        if re.search(rf'resolve(?:\s+to)?\s+["“]?{outcome}["”]?', canceled):
            return outcome
    return "unknown"


def _poly_event(payload: dict[str, Any], kickoff: datetime) -> CanonicalEvent | None:
    teams = payload.get("teams") or []
    home = next((item for item in teams if item.get("ordering") == "home"), None)
    away = next((item for item in teams if item.get("ordering") == "away"), None)
    if not home or not away:
        return None

    def aliases(team: dict[str, Any]) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(str(value) for value in (team.get("name"), team.get("alias")) if value)
        )

    series = payload.get("series") or []
    league = str(series[0].get("title") or "") if series else ""
    return CanonicalEvent(
        platform="polymarket",
        event_id=str(payload.get("gameId") or payload["id"]),
        title=str(payload.get("title") or payload["id"]),
        home_team=str(home["name"]),
        away_team=str(away["name"]),
        home_aliases=aliases(home),
        away_aliases=aliases(away),
        league=league,
        kickoff=kickoff,
        market_url=f"https://polymarket.com/event/{payload.get('slug') or payload['id']}",
    )


def _poly_market(
    payload: dict[str, Any],
    *,
    event: CanonicalEvent,
) -> CanonicalMarket | None:
    kind_value = str(payload.get("sportsMarketType") or "")
    try:
        kind = MarketKind(kind_value)
    except ValueError:
        return None
    if (
        not payload.get("active", True)
        or payload.get("closed")
        or not payload.get("acceptingOrders", True)
        or not payload.get("enableOrderBook")
    ):
        return None
    outcomes = _array(payload.get("outcomes"))
    refs = _array(payload.get("clobTokenIds"))
    if len(outcomes) != 2 or len(refs) != 2:
        return None
    description = str(payload.get("description") or "")
    scope = _poly_scope(description)
    void_policy = _poly_void_policy(description)
    line = _decimal(payload.get("line"))
    proposition = ""
    ordered_outcomes = outcomes
    ordered_refs = refs

    if kind is MarketKind.MONEYLINE:
        selection = str((payload.get("marketMetadata") or {}).get("opticOddsSelectionLine") or "")
        mapping = {"home": "home_win", "draw": "draw", "away": "away_win"}
        proposition = mapping.get(selection.casefold(), "")
        if not proposition or tuple(item.casefold() for item in outcomes) != ("yes", "no"):
            return None
        line = None
    elif kind is MarketKind.TOTALS:
        labels = {label.casefold(): index for index, label in enumerate(outcomes)}
        if line is None or "over" not in labels or "under" not in labels:
            return None
        ordered_outcomes = (outcomes[labels["over"]], outcomes[labels["under"]])
        ordered_refs = (refs[labels["over"]], refs[labels["under"]])
        proposition = "total"
    else:
        if line is None:
            return None
        first = normalize_team_name(outcomes[0])
        home = normalize_team_name(event.home_team)
        away = normalize_team_name(event.away_team)
        if first == home:
            ordered_outcomes = outcomes
            ordered_refs = refs
        elif first == away:
            line = -line
            ordered_outcomes = (outcomes[1], outcomes[0])
            ordered_refs = (refs[1], refs[0])
        else:
            return None
        proposition = "home_spread"

    return CanonicalMarket(
        platform="polymarket",
        market_id=str(payload["id"]),
        event_id=event.event_id,
        kind=kind,
        proposition=proposition,
        line=line,
        outcome_one=ordered_outcomes[0],
        outcome_two=ordered_outcomes[1],
        outcome_one_ref=ordered_refs[0],
        outcome_two_ref=ordered_refs[1],
        market_url=event.market_url,
        settlement_scope=scope,
        void_policy=void_policy,
        condition_id=str(payload.get("conditionId") or ""),
    )


def parse_polymarket_catalog(
    payloads: list[dict[str, Any]],
    *,
    start_time: datetime,
    end_time: datetime,
) -> PlatformCatalog:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for payload in payloads:
        grouped[str(payload.get("gameId") or payload["id"])].append(payload)

    events: list[CanonicalEvent] = []
    markets: list[CanonicalMarket] = []
    rejections: list[MatchRejection] = []
    for event_id, group in grouped.items():
        representative = group[0]
        kickoff = _datetime(representative.get("startTime"))
        if (
            kickoff is None
            or not start_time < kickoff <= end_time
            or any(item.get("closed") or item.get("ended") or item.get("live") for item in group)
        ):
            rejections.append(MatchRejection(event_id, "outside_upcoming_window"))
            continue
        event = _poly_event(representative, kickoff)
        if event is None:
            rejections.append(MatchRejection(event_id, "missing_official_teams"))
            continue
        events.append(event)
        canonical: dict[str, CanonicalMarket] = {}
        for item in group:
            for market_payload in item.get("markets") or []:
                market = _poly_market(dict(market_payload), event=event)
                if market is None:
                    continue
                canonical.setdefault(market.market_id, market)
        markets.extend(canonical.values())
    return PlatformCatalog(tuple(events), tuple(markets), tuple(rejections))


def _sx_void_policy(value: Any) -> str:
    text = str(value or "").upper()
    return "stake_refund" if "NO_GAME" in text else "unknown"


def _sx_slug(value: Any) -> str:
    normalized = str(value or "").strip().casefold().replace(" ", "-")
    return quote(normalized, safe="-_()")


def _sx_league_url(payload: dict[str, Any]) -> str:
    league_slug = _sx_slug(payload.get("leagueLabel"))
    if not league_slug:
        return "https://sx.bet/soccer"
    return f"https://sx.bet/soccer/{league_slug}"


def _sx_market_url(payload: dict[str, Any], *, proposition: str) -> str:
    base = _sx_league_url(payload)
    if not _sx_slug(payload.get("leagueLabel")):
        return base
    event_id = quote(str(payload.get("sportXeventId") or ""), safe="")
    market_hash = quote(str(payload.get("marketHash") or ""), safe="")
    type_id = int(payload.get("type") or 0)
    if type_id == 1:
        target = {
            "home_win": "TEAM_ONE_1X2",
            "draw": "TIE_1X2",
            "away_win": "TEAM_TWO_1X2",
        }.get(proposition)
        bet_group = "1X2"
    elif type_id == 2:
        target = "OVER_UNDER"
        bet_group = "game-lines"
    elif type_id == 3:
        target = "SPREAD"
        bet_group = "game-lines"
    else:
        target = None
        bet_group = ""
    if not event_id or not market_hash or not target:
        return base
    return f"{base}/{bet_group}/{event_id}/{target}/{market_hash}"


def parse_sx_catalog(
    payloads: list[dict[str, Any]],
    *,
    start_time: datetime,
    end_time: datetime,
) -> PlatformCatalog:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rejections: list[MatchRejection] = []
    for payload in payloads:
        grouped[str(payload.get("sportXeventId") or "")].append(payload)

    events: list[CanonicalEvent] = []
    markets: list[CanonicalMarket] = []
    for event_id, group in grouped.items():
        representative = group[0]
        kickoff = datetime.fromtimestamp(int(representative.get("gameTime") or 0), tz=UTC)
        if not event_id or not start_time < kickoff <= end_time:
            rejections.append(MatchRejection(event_id or "unknown", "outside_upcoming_window"))
            continue
        home = str(representative.get("teamOneName") or "")
        away = str(representative.get("teamTwoName") or "")
        if not home or not away:
            rejections.append(MatchRejection(event_id, "missing_official_teams"))
            continue
        event = CanonicalEvent(
            platform="sx",
            event_id=event_id,
            title=f"{home} vs. {away}",
            home_team=home,
            away_team=away,
            home_aliases=(home,),
            away_aliases=(away,),
            league=str(representative.get("leagueLabel") or ""),
            kickoff=kickoff,
            market_url=_sx_league_url(representative),
        )
        events.append(event)
        canonical: dict[str, CanonicalMarket] = {}
        for item in group:
            if str(item.get("status") or "").upper() != "ACTIVE":
                continue
            type_id = int(item.get("type") or 0)
            kind_by_type = {1: MarketKind.MONEYLINE, 2: MarketKind.TOTALS, 3: MarketKind.SPREADS}
            kind = kind_by_type.get(type_id)
            if kind is None:
                continue
            market_id = str(item.get("marketHash") or "")
            outcome_one = str(item.get("outcomeOneName") or "")
            outcome_two = str(item.get("outcomeTwoName") or "")
            outcome_one_ref = f"{market_id}:one"
            outcome_two_ref = f"{market_id}:two"
            line = _decimal(item.get("line"))
            proposition = ""
            if kind is MarketKind.MONEYLINE:
                normalized = normalize_team_name(outcome_one)
                if normalized == normalize_team_name(home):
                    proposition = "home_win"
                elif normalized == normalize_team_name(away):
                    proposition = "away_win"
                elif normalized in {"tie", "draw"}:
                    proposition = "draw"
                line = None
            elif kind is MarketKind.TOTALS:
                proposition = "total"
                one_is_over = outcome_one.casefold().startswith("over")
                two_is_over = outcome_two.casefold().startswith("over")
                if one_is_over == two_is_over:
                    continue
                if not one_is_over:
                    outcome_one, outcome_two = outcome_two, outcome_one
                    outcome_one_ref, outcome_two_ref = outcome_two_ref, outcome_one_ref
            else:
                if not (
                    normalize_team_name(outcome_one).startswith(normalize_team_name(home))
                    and normalize_team_name(outcome_two).startswith(normalize_team_name(away))
                ):
                    continue
                proposition = "home_spread"
            if (
                not market_id
                or not proposition
                or (kind is not MarketKind.MONEYLINE and line is None)
            ):
                continue
            market = CanonicalMarket(
                platform="sx",
                market_id=market_id,
                event_id=event_id,
                kind=kind,
                proposition=proposition,
                line=line,
                outcome_one=outcome_one,
                outcome_two=outcome_two,
                outcome_one_ref=outcome_one_ref,
                outcome_two_ref=outcome_two_ref,
                market_url=_sx_market_url(item, proposition=proposition),
                settlement_scope="regulation",
                void_policy=_sx_void_policy(item.get("outcomeVoidName")),
            )
            canonical.setdefault(market.market_id, market)
        markets.extend(canonical.values())
    return PlatformCatalog(tuple(events), tuple(markets), tuple(rejections))
