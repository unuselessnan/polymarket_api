"""Classify football market families and identify knockout matches."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

REGULAR_MARKET_FAMILIES = (
    "moneyline",
    "spreads",
    "totals",
    "both_teams_to_score",
    "soccer_team_totals",
    "soccer_halftime_result",
    "soccer_second_half_result",
    "soccer_exact_score",
    "soccer_first_to_score",
    "first_half_totals",
    "second_half_totals",
    "both_teams_to_score_first_half",
    "both_teams_to_score_second_half",
    "soccer_first_half_team_totals",
    "soccer_second_half_team_totals",
)

KNOCKOUT_ONLY_FAMILIES = (
    "soccer_team_to_advance",
    "soccer_extra_time",
    "soccer_penalty_shootout",
)

EXACT_FAMILY_COUNTS = {
    "moneyline": 3,
    "soccer_halftime_result": 3,
    "soccer_second_half_result": 3,
    "soccer_exact_score": 17,
    "soccer_first_to_score": 3,
}

_KNOCKOUT_COMPOUND_TEXT = re.compile(
    r"(?:\bround\s+of\s+(?:16|32)\b|"
    r"\bquarter[ -]?finals?\b|"
    r"\bsemi[ -]?finals?\b|"
    r"\bknock[ -]?out\b|"
    r"\bplay[ -]?offs?\b)",
    flags=re.IGNORECASE,
)
_STAGE_FINAL_TEXT = re.compile(r"\bfinals?\b", flags=re.IGNORECASE)
_TITLE_FINAL_TEXT = re.compile(
    r"\bfinals?\b(?!\s+(?:results?|scores?)\b)", flags=re.IGNORECASE
)
_DESCRIPTION_FINAL_TEXT = re.compile(
    r"(?:\b(?:cup|championship|tournament|competition|league)\s+finals?\b"
    r"(?!\s+(?:results?|scores?)\b)|"
    r"\bfinals?\s+(?:match|round|stage|tie)\b)",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class FamilyMetric:
    family: str
    actual_count: int
    required_minimum_count: int | None = None
    required_exact_count: int | None = None


@dataclass(frozen=True, slots=True)
class MetadataReason:
    code: str
    family: str | None = None
    market_id: str | None = None
    token_id: str | None = None
    expected_count: int | None = None
    actual_count: int | None = None


@dataclass(frozen=True, slots=True)
class MetadataValidation:
    knockout: bool
    family_metrics: Mapping[str, FamilyMetric]
    reasons: tuple[MetadataReason, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "family_metrics", MappingProxyType(dict(self.family_metrics))
        )
        object.__setattr__(self, "reasons", tuple(self.reasons))

    @property
    def accepted(self) -> bool:
        return not self.reasons


def _external_array(value: Any) -> tuple[Any, ...] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, (list, tuple)):
        return None
    return tuple(value)


def classify_market_family(
    market: Mapping[str, Any], *, root_match_event: bool
) -> str:
    """Return the official type, except root blank/unknown markets are moneyline."""
    official_type = str(market.get("sportsMarketType") or "").strip()
    if root_match_event and official_type.lower() in {"", "unknown"}:
        return "moneyline"
    return official_type or "unknown"


def required_market_families(*, knockout: bool) -> tuple[str, ...]:
    if knockout:
        return (*REGULAR_MARKET_FAMILIES, *KNOCKOUT_ONLY_FAMILIES)
    return REGULAR_MARKET_FAMILIES


def detect_knockout(
    markets: Iterable[Mapping[str, Any]],
    *,
    stage: str | None = None,
    description: str | None = None,
    title: str | None = None,
) -> bool:
    """Detect knockout status only from official market families or clear metadata."""
    if any(
        classify_market_family(market, root_match_event=True)
        in KNOCKOUT_ONLY_FAMILIES
        for market in markets
    ):
        return True
    if any(
        _KNOCKOUT_COMPOUND_TEXT.search(value or "")
        for value in (stage, description, title)
    ):
        return True
    if _STAGE_FINAL_TEXT.search(stage or ""):
        return True
    if _TITLE_FINAL_TEXT.search(title or ""):
        return True
    return bool(_DESCRIPTION_FINAL_TEXT.search(description or ""))


def validate_market_metadata(
    markets: Iterable[Mapping[str, Any]],
    *,
    root_match_event: bool = True,
    stage: str | None = None,
    description: str | None = None,
    title: str | None = None,
) -> MetadataValidation:
    """Validate the required market-family inventory for one official match."""
    market_rows = tuple(markets)
    knockout = detect_knockout(
        market_rows,
        stage=stage,
        description=description,
        title=title,
    )
    family_counts = Counter(
        classify_market_family(market, root_match_event=root_match_event)
        for market in market_rows
    )
    metrics: dict[str, FamilyMetric] = {}
    reasons: list[MetadataReason] = []
    for family in required_market_families(knockout=knockout):
        actual = family_counts[family]
        exact = EXACT_FAMILY_COUNTS.get(family)
        metrics[family] = FamilyMetric(
            family=family,
            actual_count=actual,
            required_minimum_count=None if exact is not None else 1,
            required_exact_count=exact,
        )
        if exact is not None and actual != exact:
            reasons.append(
                MetadataReason(
                    code="incorrect_family_count",
                    family=family,
                    expected_count=exact,
                    actual_count=actual,
                )
            )
        elif exact is None and actual < 1:
            reasons.append(
                MetadataReason(
                    code="missing_family",
                    family=family,
                    expected_count=1,
                    actual_count=actual,
                )
            )

    seen_tokens: set[str] = set()
    for market in market_rows:
        raw_market_id = str(market.get("id") or "").strip()
        market_id = raw_market_id or None
        condition_id = str(
            market.get("conditionId") or market.get("condition_id") or ""
        ).strip()
        outcomes = _external_array(market.get("outcomes"))
        tokens = _external_array(market.get("clobTokenIds", market.get("token_ids")))
        if market_id is None:
            reasons.append(MetadataReason(code="missing_market_id"))
        if not condition_id:
            reasons.append(
                MetadataReason(code="missing_condition_id", market_id=market_id)
            )
        if not outcomes:
            reasons.append(MetadataReason(code="missing_outcomes", market_id=market_id))
        else:
            seen_outcomes: set[str] = set()
            for outcome in outcomes:
                if outcome is None or outcome == "":
                    reasons.append(
                        MetadataReason(code="empty_outcome", market_id=market_id)
                    )
                elif not isinstance(outcome, str):
                    reasons.append(
                        MetadataReason(code="invalid_outcome", market_id=market_id)
                    )
                elif outcome != outcome.strip():
                    reasons.append(
                        MetadataReason(
                            code="noncanonical_outcome", market_id=market_id
                        )
                    )
                elif outcome in seen_outcomes:
                    reasons.append(
                        MetadataReason(code="duplicate_outcome", market_id=market_id)
                    )
                else:
                    seen_outcomes.add(outcome)
        if not tokens:
            reasons.append(MetadataReason(code="missing_tokens", market_id=market_id))
        if outcomes is not None and tokens is not None and len(outcomes) != len(tokens):
            reasons.append(
                MetadataReason(
                    code="outcome_token_length_mismatch", market_id=market_id
                )
            )
        if tokens:
            for token_id in tokens:
                if token_id is None or token_id == "":
                    reasons.append(MetadataReason(code="empty_token", market_id=market_id))
                elif not isinstance(token_id, str):
                    reasons.append(
                        MetadataReason(code="invalid_token", market_id=market_id)
                    )
                elif token_id != token_id.strip():
                    reasons.append(
                        MetadataReason(code="noncanonical_token", market_id=market_id)
                    )
                elif token_id in seen_tokens:
                    reasons.append(
                        MetadataReason(
                            code="duplicate_token",
                            market_id=market_id,
                            token_id=token_id,
                        )
                    )
                else:
                    seen_tokens.add(token_id)
        order_book_enabled = market.get(
            "enableOrderBook", market.get("order_book_enabled")
        )
        if order_book_enabled is not True:
            reasons.append(
                MetadataReason(code="order_book_unavailable", market_id=market_id)
            )
        if market.get("available") is False or market.get(
            "unavailableReason", market.get("unavailable_reason")
        ):
            reasons.append(MetadataReason(code="market_unavailable", market_id=market_id))

    return MetadataValidation(
        knockout=knockout,
        family_metrics=metrics,
        reasons=tuple(reasons),
    )
