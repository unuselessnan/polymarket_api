import pytest

from polymarket_dashboard.ui_state import update_selection


@pytest.mark.parametrize(
    ("action", "picked", "expected"),
    [
        ("select_all", (), ("a", "b", "c")),
        ("clear", (), ()),
        ("invert", (), ("b",)),
        ("only", ("c",), ("c",)),
        ("hide", ("a",), ("c",)),
    ],
)
def test_update_selection_supports_all_clear_invert_only_and_hide(action, picked, expected):
    updated = update_selection(
        current=("a", "c"),
        available=("a", "b", "c"),
        action=action,
        picked=picked,
    )

    assert updated == expected
