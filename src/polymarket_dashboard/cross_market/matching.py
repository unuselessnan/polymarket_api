"""Conservative event and market matching across official platform metadata."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from difflib import SequenceMatcher

from .models import (
    CanonicalEvent,
    CanonicalMarket,
    EventMatch,
    EventMatchResult,
    MarketMatch,
    MarketMatchResult,
    MatchRejection,
)

MAX_KICKOFF_DELTA_SECONDS = 10 * 60
MIN_TEAM_SIMILARITY = 0.82
CLUB_WORDS = frozenset(
    {"ac", "afc", "cd", "cf", "club", "fc", "fk", "gnk", "kff", "kks", "pfc", "pfk", "sc", "sk"}
)
CHARACTER_FOLD = str.maketrans({"ø": "o", "ð": "d", "đ": "d", "ł": "l", "þ": "th"})


def normalize_team_name(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold().translate(CHARACTER_FOLD))
    ascii_value = "".join(character for character in folded if not unicodedata.combining(character))
    words = re.findall(r"[a-z0-9]+", ascii_value)
    meaningful = [word for word in words if word not in CLUB_WORDS]
    return " ".join(meaningful or words)


def _similarity(left: tuple[str, ...], right: str) -> float:
    normalized_right = normalize_team_name(right)
    return max(
        (
            SequenceMatcher(None, normalize_team_name(candidate), normalized_right).ratio()
            for candidate in left
        ),
        default=0.0,
    )


def match_events(
    polymarket_events: list[CanonicalEvent],
    sx_events: list[CanonicalEvent],
) -> EventMatchResult:
    matches: list[EventMatch] = []
    rejections: list[MatchRejection] = []
    candidates_by_event: dict[str, list[tuple[CanonicalEvent, float, float, int]]] = {}
    for poly in polymarket_events:
        candidates: list[tuple[CanonicalEvent, float, float, int]] = []
        for sx in sx_events:
            delta = abs(int((poly.kickoff - sx.kickoff).total_seconds()))
            if delta > MAX_KICKOFF_DELTA_SECONDS:
                continue
            home = _similarity(poly.home_aliases, sx.home_team)
            away = _similarity(poly.away_aliases, sx.away_team)
            if home >= MIN_TEAM_SIMILARITY and away >= MIN_TEAM_SIMILARITY:
                candidates.append((sx, home, away, delta))
        candidates_by_event[poly.event_id] = candidates

    reverse_candidate_count: dict[str, int] = {}
    for candidates in candidates_by_event.values():
        if len(candidates) == 1:
            sx_id = candidates[0][0].event_id
            reverse_candidate_count[sx_id] = reverse_candidate_count.get(sx_id, 0) + 1

    for poly in polymarket_events:
        candidates = candidates_by_event[poly.event_id]
        if len(candidates) != 1:
            rejections.append(
                MatchRejection(
                    source_id=poly.event_id,
                    reason=(
                        "ambiguous_event_match" if len(candidates) > 1 else "no_strict_event_match"
                    ),
                    details=f"candidate_count={len(candidates)}",
                )
            )
            continue
        sx, home, away, delta = candidates[0]
        if reverse_candidate_count[sx.event_id] != 1:
            rejections.append(
                MatchRejection(
                    source_id=poly.event_id,
                    reason="ambiguous_event_match",
                    details=f"reverse_candidate_count={reverse_candidate_count[sx.event_id]}",
                )
            )
            continue
        matches.append(
            EventMatch(
                polymarket=poly,
                sx=sx,
                kickoff_delta_seconds=delta,
                home_similarity=round(home, 4),
                away_similarity=round(away, 4),
            )
        )
    return EventMatchResult(matches=tuple(matches), rejections=tuple(rejections))


def _market_key(market: CanonicalMarket) -> tuple[object, ...]:
    return (
        market.kind,
        market.proposition,
        market.line,
        market.settlement_scope,
        market.void_policy,
    )


def _normal_settlement_market_key(market: CanonicalMarket) -> tuple[object, ...]:
    return (
        market.kind,
        market.proposition,
        market.line,
        market.settlement_scope,
    )


def _match_markets_by_key(
    polymarket_markets: list[CanonicalMarket],
    sx_markets: list[CanonicalMarket],
    *,
    key: Callable[[CanonicalMarket], tuple[object, ...]],
    missing_reason: str,
    ambiguous_reason: str,
) -> MarketMatchResult:
    matches: list[MarketMatch] = []
    rejections: list[MatchRejection] = []
    candidates_by_market = {
        poly.market_id: [sx for sx in sx_markets if key(sx) == key(poly)]
        for poly in polymarket_markets
    }
    reverse_candidate_count: dict[str, int] = {}
    for candidates in candidates_by_market.values():
        if len(candidates) == 1:
            sx_id = candidates[0].market_id
            reverse_candidate_count[sx_id] = reverse_candidate_count.get(sx_id, 0) + 1

    for poly in polymarket_markets:
        candidates = candidates_by_market[poly.market_id]
        if len(candidates) != 1:
            rejections.append(
                MatchRejection(
                    source_id=poly.market_id,
                    reason=ambiguous_reason if len(candidates) > 1 else missing_reason,
                    details=f"candidate_count={len(candidates)}",
                )
            )
            continue
        sx = candidates[0]
        if reverse_candidate_count[sx.market_id] != 1:
            rejections.append(
                MatchRejection(
                    source_id=poly.market_id,
                    reason=ambiguous_reason,
                    details=f"reverse_candidate_count={reverse_candidate_count[sx.market_id]}",
                )
            )
            continue
        settlement_compatible = poly.void_policy == sx.void_policy
        warning = ""
        if not settlement_compatible:
            warning = (
                "异常结算风险：Polymarket 取消/作废规则为 "
                f"{poly.void_policy}；SX Bet 为 {sx.void_policy}"
            )
        matches.append(
            MarketMatch(
                polymarket=poly,
                sx=sx,
                settlement_compatible=settlement_compatible,
                settlement_warning=warning,
            )
        )
    return MarketMatchResult(matches=tuple(matches), rejections=tuple(rejections))


def match_markets(
    polymarket_markets: list[CanonicalMarket],
    sx_markets: list[CanonicalMarket],
) -> MarketMatchResult:
    return _match_markets_by_key(
        polymarket_markets,
        sx_markets,
        key=_market_key,
        missing_reason="no_strict_market_match",
        ambiguous_reason="ambiguous_market_match",
    )


def match_markets_for_normal_settlement(
    polymarket_markets: list[CanonicalMarket],
    sx_markets: list[CanonicalMarket],
) -> MarketMatchResult:
    """Match normal-result semantics while keeping void-policy risk explicit."""
    return _match_markets_by_key(
        polymarket_markets,
        sx_markets,
        key=_normal_settlement_market_key,
        missing_reason="no_normal_settlement_match",
        ambiguous_reason="ambiguous_normal_settlement_match",
    )
