# Fixed Totals Lines Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Render the six fixed full-match totals lines from O/U 0.5 through O/U 5.5 immediately, without a preliminary Gamma discovery request.

**Architecture:** Keep fixed totals configuration in `strategy_page.py`, where Streamlit owns the session-only strategy form. Remove the page's dependency on `TotalsDiscoveryResult`; retain the official Gamma event-detail validation already performed by `StrategyDataService.fetch_dataset` so each selected line and Over/Under token remains authoritative.

**Tech Stack:** Python 3.11+, Streamlit 1.59 AppTest, pytest, Ruff

---

## File structure

- Modify `tests/test_strategy_page.py`: specify fixed-line rendering, no discovery call, state preservation, result invalidation, and sync configuration.
- Modify `src/polymarket_dashboard/strategy_page.py`: own the fixed six-line tuple, initialize/read/snapshot totals state without discovery, render the controls immediately, and invalidate stale results by data scope.
- Modify `README.md`: document the fixed controls and the retained official validation during synchronization.

### Task 1: Specify the fixed totals page behavior

**Files:**
- Modify: `tests/test_strategy_page.py:113-284`

- [ ] **Step 1: Remove discovery objects from the totals AppTest fixture**

Change the fixture declaration to `def _totals_strategy_script() -> str:`, remove `failure_rows`, and replace its imports and fake discovery method with a service that only provides competition loading and dataset synchronization:

```python
from polymarket_dashboard.strategy_sync import (
    CompetitionInfo, StrategyDataset, SyncReport, sync_scope_key,
)

class FakeService:
    def load_competitions(self, *, now, force=False):
        return [CompetitionInfo(
            series_id="11433", sport_code="fifwc", title="FIFA World Cup",
            slug="soccer-fifwc", season_start=None, active=True, updated_at=now,
        )]

    def fetch_dataset(self, config, *, now):
        st.session_state["totals_fetch_calls"] += 1
        st.session_state["last_totals_kind"] = config.strategy_kind
        st.session_state["last_totals_legs"] = tuple(
            (leg.key, leg.label, leg.outcome_label, leg.take_profit_percentage)
            for leg in config.selected_legs
        )
        return StrategyDataset(
            scope_key=sync_scope_key(config), matches=(),
            report=SyncReport(
                discovered_matches=0, updated_matches=0,
                downloaded_price_points=0, failed_tokens=0, failed_batches=0,
            ),
            open_matches=0,
        )
```

- [ ] **Step 2: Write the failing fixed-line page test**

Replace the scan-based test with assertions that the page renders every fixed line immediately and never exposes the scan button:

```python
def test_totals_page_uses_fixed_lines_without_discovery_and_syncs_legs():
    app = AppTest.from_string(_totals_strategy_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.radio, "策略类型").set_value("总球数")
    app.run()

    assert not app.exception
    assert [item.label for item in app.checkbox] == [
        "O/U 0.5", "O/U 1.5", "O/U 2.5",
        "O/U 3.5", "O/U 4.5", "O/U 5.5",
    ]
    assert not any(item.label == "扫描官方总球数盘口" for item in app.button)
    assert {item.label for item in app.checkbox if item.value} == {"O/U 2.5"}
    assert all(
        _by_label(app.radio, f"O/U {line} 方向").value == "Over"
        for line in ("0.5", "1.5", "2.5", "3.5", "4.5", "5.5")
    )

    _by_label(app.checkbox, "O/U 3.5").set_value(True)
    _by_label(app.radio, "O/U 3.5 方向").set_value("Under")
    app.run()
    assert _by_label(app.number_input, "本场总投入（$）").value == 20.0

    _by_label(app.button, "同步并回测").click()
    app.run()

    assert not app.exception
    assert app.session_state["totals_fetch_calls"] == 1
    assert app.session_state["last_totals_kind"] == "totals"
    assert app.session_state["last_totals_legs"] == (
        ("2.5", "O/U 2.5", "Over", 300.0),
        ("3.5", "O/U 3.5", "Under", 300.0),
    )
```

- [ ] **Step 3: Write the failing scope-change preservation test**

Add a separate test proving that fixed settings remain while stale results are discarded:

```python
def test_totals_scope_change_preserves_fixed_settings_and_clears_dataset():
    app = AppTest.from_string(_totals_strategy_script(), default_timeout=10).run()
    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.radio, "策略类型").set_value("总球数")
    app.run()
    _by_label(app.checkbox, "O/U 3.5").set_value(True)
    _by_label(app.radio, "O/U 3.5 方向").set_value("Under")
    app.run()
    _by_label(app.button, "同步并回测").click()
    app.run()
    assert "strategy_dataset::totals" in app.session_state

    app.date_input[0].set_value((date(2026, 6, 1), date(2026, 6, 30)))
    app.run()

    assert [item.label for item in app.checkbox] == [
        "O/U 0.5", "O/U 1.5", "O/U 2.5",
        "O/U 3.5", "O/U 4.5", "O/U 5.5",
    ]
    assert {item.label for item in app.checkbox if item.value} == {
        "O/U 2.5", "O/U 3.5",
    }
    assert _by_label(app.radio, "O/U 3.5 方向").value == "Under"
    assert "strategy_dataset::totals" not in app.session_state
```

- [ ] **Step 4: Run the focused tests and verify RED**

Run:

```powershell
python -m pytest tests/test_strategy_page.py -k "totals_page_uses_fixed or totals_scope_change" -v
```

Expected: FAIL because the page still renders the scan button and does not expose fixed controls before discovery.

- [ ] **Step 5: Commit the failing tests**

```powershell
git add -- tests/test_strategy_page.py
git commit -m "test: specify fixed totals controls"
```

### Task 2: Render and manage fixed totals lines

**Files:**
- Modify: `src/polymarket_dashboard/strategy_page.py:32-270`
- Modify: `src/polymarket_dashboard/strategy_page.py:827-1031`
- Test: `tests/test_strategy_page.py`

- [ ] **Step 1: Define the fixed line keys and remove discovery dependencies**

Remove `StrategyScope`, `TotalsDiscoveryResult`, and `totals_discovery_scope_key` from the imports, remove `TOTALS_DISCOVERY_KEY`, and define:

```python
FIXED_TOTALS_LINES = ("0.5", "1.5", "2.5", "3.5", "4.5", "5.5")
TOTALS_DATA_SCOPE_KEY = "strategy_totals_data_scope"
```

- [ ] **Step 2: Read and snapshot totals state from the fixed tuple**

Replace the discovery-dependent helpers with:

```python
def _selected_totals_legs_from_state() -> tuple[StrategyLegConfig, ...]:
    return tuple(
        StrategyLegConfig(
            key=line,
            label=f"O/U {line}",
            outcome_label=cast(
                OutcomeLabel,
                st.session_state.get(f"{TOTAL_OUTCOME_KEY}{line}", "Over"),
            ),
            take_profit_percentage=float(
                st.session_state.get(f"{TOTAL_TAKE_PROFIT_KEY}{line}", 300.0)
            ),
        )
        for line in FIXED_TOTALS_LINES
        if st.session_state.get(f"{TOTAL_ENABLED_KEY}{line}", False)
    )


def _snapshot_totals_leg_state() -> None:
    st.session_state[TOTALS_LEG_STATE_KEY] = {
        line: (
            bool(st.session_state.get(f"{TOTAL_ENABLED_KEY}{line}", False)),
            st.session_state.get(f"{TOTAL_OUTCOME_KEY}{line}", "Over"),
            float(st.session_state.get(f"{TOTAL_TAKE_PROFIT_KEY}{line}", 300.0)),
        )
        for line in FIXED_TOTALS_LINES
    }
```

Make `_selected_legs_from_state()` call `_selected_totals_legs_from_state()` directly.

- [ ] **Step 3: Initialize all six totals controls in session memory**

Add this loop to `_initialize_strategy_state()` before calculating the initial total stake:

```python
    totals_state = dict(st.session_state.get(TOTALS_LEG_STATE_KEY, {}))
    for line in FIXED_TOTALS_LINES:
        enabled, outcome, take_profit = totals_state.get(
            line,
            (line == "2.5", "Over", 300.0),
        )
        st.session_state.setdefault(f"{TOTAL_ENABLED_KEY}{line}", enabled)
        st.session_state.setdefault(f"{TOTAL_OUTCOME_KEY}{line}", outcome)
        st.session_state.setdefault(f"{TOTAL_TAKE_PROFIT_KEY}{line}", take_profit)
```

- [ ] **Step 4: Replace the scan UI with immediate fixed controls**

Build a data-scope tuple from the selected competitions and dates, clear only stale totals datasets/reports/auto-sync state when that tuple changes, then render three columns for each fixed line:

```python
        expected_data_scope = (
            tuple(sorted(selected_ids)), date_mode, start_date, end_date
        ) if selected_ids and has_dates else None
        if st.session_state.get(TOTALS_DATA_SCOPE_KEY) != expected_data_scope:
            st.session_state[TOTALS_DATA_SCOPE_KEY] = expected_data_scope
            st.session_state.pop("strategy_dataset::totals", None)
            st.session_state.pop("strategy_sync_report::totals", None)
            st.session_state.pop("strategy_auto_scope::totals", None)
            st.session_state.pop("strategy_last_auto_sync::totals", None)

        total_header = st.columns(
            [1.6, 1.4, 2.2], vertical_alignment="bottom", gap="medium"
        )
        for column, title in zip(
            total_header, ("盘口", "方向", "止盈（%）"), strict=True
        ):
            column.markdown(f"**{title}**")
        for line in FIXED_TOTALS_LINES:
            label = f"O/U {line}"
            row = st.columns(
                [1.6, 1.4, 2.2], vertical_alignment="bottom", gap="medium"
            )
            row[0].checkbox(
                label,
                key=f"{TOTAL_ENABLED_KEY}{line}",
                on_change=_leg_selection_changed,
            )
            row[1].radio(
                f"{label} 方向",
                options=("Over", "Under"),
                horizontal=True,
                key=f"{TOTAL_OUTCOME_KEY}{line}",
                label_visibility="collapsed",
            )
            row[2].number_input(
                f"{label} 止盈（%）",
                min_value=100.0,
                step=10.0,
                key=f"{TOTAL_TAKE_PROFIT_KEY}{line}",
                label_visibility="collapsed",
            )
        _snapshot_totals_leg_state()
```

Update the caption to state that the six lines are fixed and official line/token validation happens during synchronization.

- [ ] **Step 5: Remove discovery gating from configuration**

Select totals legs directly, remove `discovery_ready`, and change the invalid-config warning to:

```python
st.warning("请完成赛事、日期和盘口腿选择，并提供有效预算。")
```

- [ ] **Step 6: Run the focused tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_strategy_page.py -k "totals_page_uses_fixed or totals_scope_change" -v
```

Expected: 2 passed.

- [ ] **Step 7: Run all strategy-page tests**

Run:

```powershell
python -m pytest tests/test_strategy_page.py -q
```

Expected: all tests pass without warnings or Streamlit exceptions.

- [ ] **Step 8: Commit the implementation**

```powershell
git add -- src/polymarket_dashboard/strategy_page.py
git commit -m "feat: use fixed totals lines"
```

### Task 3: Update user documentation and verify the repository

**Files:**
- Modify: `README.md:20`
- Modify: `README.md:54-56`
- Modify: `README.md:83`

- [ ] **Step 1: Document the fixed lines and official sync validation**

Replace scan-oriented text with these facts:

```markdown
- 全场总球数策略固定提供 `O/U 0.5` 至 `O/U 5.5` 六条半球线，可逐腿配置 `Over/Under` 与止盈；无需预先扫描。正式同步仍逐场校验 Gamma 官方 `sportsMarketType=totals` 的 `line` 和所选 outcome token，缺失盘口不合成，映射或 API 错误会明确显示。
```

Update the workflow so step 3 says the fixed six lines are immediately selectable, step 5 says event/date changes invalidate results but preserve totals parameters, and the coverage sentence says tests cover fixed totals controls plus official line/token mapping.

- [ ] **Step 2: Run the complete verification suite**

Run:

```powershell
python -m pytest -q
python -m ruff check .
```

Expected: the full test suite passes and Ruff reports `All checks passed!`.

- [ ] **Step 3: Inspect the final diff**

Run:

```powershell
git diff --check
git status --short
```

Expected: no whitespace errors; only the intended README change remains unstaged, while unrelated pre-existing untracked paths remain untouched.

- [ ] **Step 4: Commit the documentation**

```powershell
git add -- README.md
git commit -m "docs: describe fixed totals lines"
```
