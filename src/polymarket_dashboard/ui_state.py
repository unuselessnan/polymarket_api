"""Pure state transitions used by the Streamlit selection controls."""

from __future__ import annotations

from typing import Literal

SelectionAction = Literal["select_all", "clear", "invert", "only", "hide"]


def update_selection(
    *,
    current: tuple[str, ...],
    available: tuple[str, ...],
    action: SelectionAction,
    picked: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Apply a deterministic market-selection action in available-item order."""
    current_set = set(current) & set(available)
    picked_set = set(picked) & set(available)
    if action == "select_all":
        selected = set(available)
    elif action == "clear":
        selected = set()
    elif action == "invert":
        selected = set(available) - current_set
    elif action == "only":
        selected = picked_set
    elif action == "hide":
        selected = current_set - picked_set
    else:
        raise ValueError(f"unknown selection action: {action}")
    return tuple(item for item in available if item in selected)
