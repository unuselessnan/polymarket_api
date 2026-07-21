import pytest

from polymarket_dashboard.archive import (
    KNOCKOUT_ONLY_FAMILIES,
    REGULAR_MARKET_FAMILIES,
    classify_market_family,
    detect_knockout,
    required_market_families,
    validate_market_metadata,
)

EXACT_COUNT_FAMILIES = {
    "moneyline": 3,
    "soccer_halftime_result": 3,
    "soccer_second_half_result": 3,
    "soccer_exact_score": 17,
    "soccer_first_to_score": 3,
}


def official_market(family: str, index: int) -> dict:
    return {
        "id": f"{family}-{index}",
        "conditionId": f"condition-{family}-{index}",
        "sportsMarketType": family,
        "outcomes": ["Yes", "No"],
        "clobTokenIds": [f"token-{family}-{index}-yes", f"token-{family}-{index}-no"],
        "enableOrderBook": True,
    }


def complete_markets(*, knockout: bool = False) -> list[dict]:
    families = required_market_families(knockout=knockout)
    return [
        official_market(family, index)
        for family in families
        for index in range(EXACT_COUNT_FAMILIES.get(family, 1))
    ]


def test_regular_and_knockout_market_family_requirements_are_explicit():
    assert REGULAR_MARKET_FAMILIES == (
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
    assert KNOCKOUT_ONLY_FAMILIES == (
        "soccer_team_to_advance",
        "soccer_extra_time",
        "soccer_penalty_shootout",
    )
    assert required_market_families(knockout=False) == REGULAR_MARKET_FAMILIES
    assert required_market_families(knockout=True) == (
        *REGULAR_MARKET_FAMILIES,
        *KNOCKOUT_ONLY_FAMILIES,
    )


def test_only_root_unknown_or_blank_market_type_is_classified_as_moneyline():
    assert classify_market_family({"sportsMarketType": ""}, root_match_event=True) == "moneyline"
    assert (
        classify_market_family({"sportsMarketType": "unknown"}, root_match_event=True)
        == "moneyline"
    )
    assert classify_market_family({"sportsMarketType": "totals"}, root_match_event=True) == "totals"
    assert (
        classify_market_family({"sportsMarketType": "unknown"}, root_match_event=False)
        == "unknown"
    )


def test_knockout_detection_uses_official_families_and_clear_phrases_only():
    assert detect_knockout([{"sportsMarketType": "soccer_penalty_shootout"}])
    assert detect_knockout([], stage="Round of 16")
    assert detect_knockout([], description="UEFA quarter-final")
    assert detect_knockout([], title="World Cup Final")
    assert detect_knockout([], stage="National Finals")
    assert detect_knockout([], title="Promotion play-off")
    assert not detect_knockout([], description="See the final score after the match")
    assert not detect_knockout([], description="Compare the final scores after the match")
    assert not detect_knockout([], title="League matchday 10")


def test_complete_regular_and_knockout_market_metadata_is_accepted():
    regular = complete_markets()
    regular[0]["sportsMarketType"] = "unknown"

    regular_result = validate_market_metadata(regular)
    knockout_result = validate_market_metadata(complete_markets(knockout=True))

    assert regular_result.accepted
    assert not regular_result.knockout
    assert regular_result.reasons == ()
    assert regular_result.family_metrics["moneyline"].actual_count == 3
    assert regular_result.family_metrics["moneyline"].required_exact_count == 3
    assert regular_result.family_metrics["soccer_exact_score"].actual_count == 17
    assert knockout_result.accepted
    assert knockout_result.knockout


def test_knockout_metadata_requires_all_three_knockout_only_families():
    result = validate_market_metadata(complete_markets(), title="World Cup Quarter-Final")

    assert not result.accepted
    assert result.knockout
    assert {
        (reason.code, reason.family, reason.expected_count, reason.actual_count)
        for reason in result.reasons
    } == {
        ("missing_family", "soccer_team_to_advance", 1, 0),
        ("missing_family", "soccer_extra_time", 1, 0),
        ("missing_family", "soccer_penalty_shootout", 1, 0),
    }


@pytest.mark.parametrize("exact_score_count", [16, 18])
def test_exact_score_requires_exactly_seventeen_official_market_rows(exact_score_count):
    markets = complete_markets()
    markets = [
        market for market in markets if market["sportsMarketType"] != "soccer_exact_score"
    ]
    markets.extend(
        official_market("soccer_exact_score", index) for index in range(exact_score_count)
    )

    result = validate_market_metadata(markets)

    reason = next(
        reason
        for reason in result.reasons
        if reason.family == "soccer_exact_score"
    )
    assert reason.code == "incorrect_family_count"
    assert reason.expected_count == 17
    assert reason.actual_count == exact_score_count


@pytest.mark.parametrize(
    ("mutation", "reason_code"),
    [
        (lambda market: market.update(id=""), "missing_market_id"),
        (lambda market: market.update(conditionId=""), "missing_condition_id"),
        (lambda market: market.update(outcomes=[]), "missing_outcomes"),
        (lambda market: market.update(clobTokenIds=[]), "missing_tokens"),
        (
            lambda market: market.update(outcomes=["Yes"]),
            "outcome_token_length_mismatch",
        ),
        (
            lambda market: market.update(clobTokenIds=["", market["clobTokenIds"][1]]),
            "empty_token",
        ),
        (
            lambda market: market.update(outcomes=[None, market["outcomes"][1]]),
            "empty_outcome",
        ),
        (
            lambda market: market.update(
                clobTokenIds=[None, market["clobTokenIds"][1]]
            ),
            "empty_token",
        ),
        (lambda market: market.update(enableOrderBook=False), "order_book_unavailable"),
    ],
)
def test_every_market_requires_an_available_official_outcome_token_mapping(
    mutation, reason_code
):
    markets = complete_markets()
    mutated_market = markets[0]
    mutation(mutated_market)

    result = validate_market_metadata(markets)

    assert not result.accepted
    assert reason_code in {reason.code for reason in result.reasons}
    matching = next(reason for reason in result.reasons if reason.code == reason_code)
    assert matching.market_id == mutated_market.get("id") or matching.market_id is None


def test_tokens_must_be_unique_across_the_entire_match():
    markets = complete_markets()
    duplicate = markets[0]["clobTokenIds"][0]
    markets[-1]["clobTokenIds"][1] = duplicate

    result = validate_market_metadata(markets)

    assert not result.accepted
    reason = next(reason for reason in result.reasons if reason.code == "duplicate_token")
    assert reason.market_id == markets[-1]["id"]
    assert reason.token_id == duplicate
