import pytest

from polymarket_dashboard.resolver import InvalidReference, parse_match_reference


@pytest.mark.parametrize(
    ("raw", "kind", "value"),
    [
        ("654615", "numeric", "654615"),
        ("90086997", "numeric", "90086997"),
        ("fifwc-bra-nor-2026-07-05", "slug", "fifwc-bra-nor-2026-07-05"),
        (
            "https://polymarket.com/event/fifwc-bra-nor-2026-07-05?tid=42",
            "slug",
            "fifwc-bra-nor-2026-07-05",
        ),
    ],
)
def test_parse_match_reference_supports_numeric_slug_and_url(raw, kind, value):
    reference = parse_match_reference(raw)

    assert reference.kind == kind
    assert reference.value == value


def test_parse_match_reference_rejects_blank_input():
    with pytest.raises(InvalidReference, match="请输入"):
        parse_match_reference("   ")


def test_parse_match_reference_rejects_non_event_url():
    with pytest.raises(InvalidReference, match="赛事链接"):
        parse_match_reference("https://polymarket.com/sports/world-cup")
