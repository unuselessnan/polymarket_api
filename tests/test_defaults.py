from polymarket_dashboard.defaults import (
    DEFAULT_STRATEGY_COMPETITION_ID,
    DEFAULT_STRATEGY_LOOKBACK_DAYS,
)
from polymarket_dashboard.strategy_page import (
    DEFAULT_STRATEGY_COMPETITION_ID as STRATEGY_PAGE_COMPETITION_ID,
)


def test_strategy_defaults_are_neutral_shared_constants():
    assert DEFAULT_STRATEGY_COMPETITION_ID == "10188"
    assert DEFAULT_STRATEGY_LOOKBACK_DAYS == 365
    assert STRATEGY_PAGE_COMPETITION_ID == DEFAULT_STRATEGY_COMPETITION_ID
