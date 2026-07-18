# Strategy Defaults and Inline Details Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the strategy page initially select Premier League, score `1-1`, and the previous 365 days, while replacing the two-step match selection flow with a “查看明细” button at the start of every match row.

**Architecture:** Keep all behavior in the existing Streamlit page module. Add page-specific default constants and stable widget keys so reruns preserve user choices, then extract the match-summary row renderer so every `MatchResult` owns a uniquely keyed detail button and the existing dialog remains unchanged.

**Tech Stack:** Python 3.11+, Streamlit 1.48+, pandas, Plotly, Pytest, Streamlit AppTest, Ruff

---

## File map

- Modify `src/polymarket_dashboard/strategy_page.py`: page defaults, stable widget state, inline match rows, and direct dialog dispatch.
- Modify `tests/test_strategy_page.py`: AppTest coverage for initial defaults, state preservation, one detail button per match, and correct dialog routing.
- Modify `tests/test_strategy_page_money.py`: preserve summary-value coverage if the summary helper is refactored for row rendering.
- Modify `README.md`: update default-selection and detail-opening instructions.

### Task 1: Page-specific initial defaults

**Files:**
- Modify: `tests/test_strategy_page.py:208-350`
- Modify: `src/polymarket_dashboard/strategy_page.py:14-114`
- Modify: `src/polymarket_dashboard/strategy_page.py:495-557`

- [ ] **Step 1: Write the failing default-state AppTest**

Add a focused AppTest whose fake catalog contains Premier League and another competition. Assert the initial values and then change them before a rerun:

```python
def test_strategy_page_uses_requested_defaults_and_preserves_user_changes():
    app = AppTest.from_string(_strategy_defaults_script(), default_timeout=10).run()

    assert not app.exception
    assert app.multiselect[0].value == ["英格兰超级联赛（Premier League）"]
    assert {item.label for item in app.checkbox if item.value} == {"1-1"}
    assert _by_label(app.number_input, "本场总投入（$）").value == 10.0
    assert app.date_input[0].value == (
        date(2025, 7, 17),
        date(2026, 7, 17),
    )

    app.multiselect[0].set_value(["世界杯（FIFA World Cup）"])
    _by_label(app.checkbox, "1-1").set_value(False)
    _by_label(app.checkbox, "0-0").set_value(True)
    app.date_input[0].set_value((date(2026, 1, 1), date(2026, 2, 1)))
    app.run()

    assert app.multiselect[0].value == ["世界杯（FIFA World Cup）"]
    assert {item.label for item in app.checkbox if item.value} == {"0-0"}
    assert app.date_input[0].value == (date(2026, 1, 1), date(2026, 2, 1))
```

The `_strategy_defaults_script()` fixture must render `render_strategy_page` with `now = datetime(2026, 7, 17, 8, tzinfo=UTC)`, a `CachedCompetition(series_id="10188", sport_code="epl", title="Premier League", ...)`, a World Cup competition, and an empty repository so the test exercises real widget initialization without network calls.

- [ ] **Step 2: Run the default-state test and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py::test_strategy_page_uses_requested_defaults_and_preserves_user_changes
```

Expected: FAIL because the competition is empty, `1-0`/`0-1` are selected, and the date begins only 30 days earlier.

- [ ] **Step 3: Add page-only constants and stable widget defaults**

In `strategy_page.py`, stop importing `DEFAULT_SELECTED_SCORES` and add:

```python
DEFAULT_STRATEGY_COMPETITION_ID = "10188"
DEFAULT_STRATEGY_SCORES = ("1-1",)
DEFAULT_STRATEGY_LOOKBACK_DAYS = 365
COMPETITION_SELECTION_KEY = "strategy_competitions"
CUSTOM_DATE_RANGE_KEY = "strategy_custom_date_range"
```

Initialize score state from `DEFAULT_STRATEGY_SCORES`:

```python
st.session_state.setdefault(
    f"{SCORE_ENABLED_KEY}{score}", score in DEFAULT_STRATEGY_SCORES
)
```

After `label_to_id` is built, derive the default label by stable ID and give the multiselect a stable key:

```python
default_competition_labels = [
    label
    for label, competition_id in label_to_id.items()
    if competition_id == DEFAULT_STRATEGY_COMPETITION_ID
]
selected_competition_labels = st.multiselect(
    "赛事",
    options=list(label_to_id),
    default=default_competition_labels,
    key=COMPETITION_SELECTION_KEY,
    help="可选择一个或多个足球赛事，并支持搜索中文或官方英文名。",
)
```

Change the date input to a 365-day initial range with a stable key:

```python
chosen = st.date_input(
    "自定义日期区间",
    value=((now - timedelta(days=DEFAULT_STRATEGY_LOOKBACK_DAYS)).date(), now.date()),
    key=CUSTOM_DATE_RANGE_KEY,
)
```

Do not modify `backtest.DEFAULT_SELECTED_SCORES`; that remains the model default for non-page callers.

- [ ] **Step 4: Update existing page expectations for the new score default**

In `test_strategy_page_exposes_seventeen_scores_linked_budgets_and_long_results`, update assertions and linked-budget expectations to reflect one initially selected score:

```python
assert {item.label for item in app.checkbox if item.value} == {"1-1"}
assert _by_label(app.number_input, "本场总投入（$）").value == 10.0

average.set_value(12.0)
app.run()
assert _by_label(app.number_input, "本场总投入（$）").value == 12.0

total.set_value(60.0)
app.run()
assert _by_label(app.number_input, "平均每比分投入（$）").value == 60.0

_by_label(app.checkbox, "0-0").set_value(True)
app.run()
assert _by_label(app.number_input, "本场总投入（$）").value == 120.0
```

When the test triggers synchronization, assert the selected scores are `("0-0", "1-1")` and the total is `120.0`.

- [ ] **Step 5: Run focused page tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py
```

Expected: all tests in the file PASS.

- [ ] **Step 6: Commit the default-state change**

```powershell
git add src/polymarket_dashboard/strategy_page.py tests/test_strategy_page.py
git commit -m "feat: set strategy page defaults"
```

### Task 2: Direct per-match detail buttons

**Files:**
- Modify: `tests/test_strategy_page.py:208-350`
- Modify: `tests/test_strategy_page_money.py:115-165`
- Modify: `src/polymarket_dashboard/strategy_page.py:242-290`
- Modify: `src/polymarket_dashboard/strategy_page.py:685-720`

- [ ] **Step 1: Write failing tests for inline buttons and routing**

Extend the page fixture to return two valid `MatchBacktestData` records with distinct `match_id`, title, kickoff, and market identifiers. Add assertions that the match summary is no longer a selectable dataframe and that both rows expose buttons:

```python
detail_buttons = [button for button in app.button if button.label == "查看明细"]
assert len(detail_buttons) == 2
assert all(not button.disabled for button in detail_buttons)
assert len(app.dataframe) == 2  # competition and score summaries only
```

Click the second uniquely keyed button and verify the second match opens:

```python
second_detail = next(
    button
    for button in detail_buttons
    if button.key == "strategy_match_detail::match-2"
)
second_detail.click()
app.run()

assert not app.exception
assert app.session_state["strategy_detail_match_id"] == "match-2"
assert any("France vs. Spain" in item.value for item in app.markdown)
```

Expected fixture behavior: both matches must survive `run_backtest`, and the repository must return the same two sources so dialog lookup is exercised without mocks.

- [ ] **Step 2: Run the inline-detail test and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py::test_strategy_page_exposes_seventeen_scores_linked_budgets_and_long_results
```

Expected: FAIL because only one bottom button exists, the match summary is still a selectable dataframe, and no row-specific key is present.

- [ ] **Step 3: Extract one normalized match-summary record**

Replace the duplicated dictionary literal inside `_match_summary_frame` with a helper reused by the frame test and row renderer:

```python
def _match_summary_record(result: MatchResult) -> dict[str, str | float]:
    return {
        "开赛时间": _format_time(result.kickoff),
        "赛事": result.competition_title,
        "比赛": result.title,
        "最终比分": result.final_score or "—",
        "资金策略": "等量投入" if result.strategy_mode == "equal_stake" else "等预期投入",
        "已买入比分": "、".join(_score_label(leg.score) for leg in result.legs),
        "整场投入": _money_for_display(result.invested) or 0.0,
        "整场盈亏": _money_for_display(result.pnl) or 0.0,
        "整场 ROI": result.roi * 100,
    }


def _match_summary_frame(report: BacktestReport) -> pd.DataFrame:
    return pd.DataFrame([_match_summary_record(result) for result in report.matches])
```

Keep `tests/test_strategy_page_money.py` assertions for column order and values unchanged so the renderer refactor cannot alter summary semantics.

- [ ] **Step 4: Render a button at the start of every match row**

Add a renderer that returns the clicked match result:

```python
MATCH_SUMMARY_HEADERS = (
    "操作", "开赛时间", "赛事", "比赛", "最终比分", "资金策略",
    "已买入比分", "整场投入", "整场盈亏", "整场 ROI",
)
MATCH_SUMMARY_WIDTHS = (1.0, 1.6, 1.7, 2.2, 1.0, 1.2, 1.5, 1.0, 1.0, 1.0)


def _render_match_summary_rows(report: BacktestReport) -> MatchResult | None:
    header = st.columns(MATCH_SUMMARY_WIDTHS)
    for column, label in zip(header, MATCH_SUMMARY_HEADERS, strict=True):
        column.markdown(f"**{label}**")

    requested: MatchResult | None = None
    for result in report.matches:
        values = _match_summary_record(result)
        row = st.container(border=True).columns(MATCH_SUMMARY_WIDTHS)
        if row[0].button(
            "查看明细",
            key=f"strategy_match_detail::{result.match_id}",
            use_container_width=True,
        ):
            requested = result
        row[1].write(values["开赛时间"])
        row[2].write(values["赛事"])
        row[3].write(values["比赛"])
        row[4].write(values["最终比分"])
        row[5].write(values["资金策略"])
        row[6].write(values["已买入比分"])
        row[7].write(f'${values["整场投入"]:,.2f}')
        row[8].write(f'${values["整场盈亏"]:,.2f}')
        row[9].write(f'{values["整场 ROI"]:.2f}%')
    return requested
```

In `render_strategy_page`, replace the selectable dataframe and bottom button with:

```python
selected_result = _render_match_summary_rows(report)
if selected_result is not None:
    source_by_id = {match.match_id: match for match in localized_matches}
    selected_source = source_by_id.get(selected_result.match_id)
    if selected_source is None:
        st.warning("当前回测结果对应的缓存比赛已变化，请重新运行回测。")
    else:
        st.session_state[DETAIL_MATCH_KEY] = selected_result.match_id
        st.session_state[DETAIL_PAGE_KEY] = 0
        st.session_state.pop(DETAIL_SCORE_KEY, None)
        _render_match_detail_dialog(selected_result, selected_source)
```

- [ ] **Step 5: Run detail and summary tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py tests/test_strategy_page_money.py
```

Expected: all tests in both files PASS, including second-match dialog routing.

- [ ] **Step 6: Commit the inline-detail change**

```powershell
git add src/polymarket_dashboard/strategy_page.py tests/test_strategy_page.py tests/test_strategy_page_money.py
git commit -m "feat: add inline match detail buttons"
```

### Task 3: Documentation and complete verification

**Files:**
- Modify: `README.md:48-56`

- [ ] **Step 1: Update user instructions**

Replace the old two-step detail instruction with the new defaults and per-row action:

```markdown
1. 首次进入策略页时默认选择英格兰超级联赛、比分 `1-1`，日期为过去 365 天；这些值均可手动修改。
6. 在“逐场明细”中点击目标比赛行首的“查看明细”，弹窗会按每页 4 个比分展示买入至完场的单价走势、止盈线和真实 SELL 成交；可放大单个比分，图表下方保留完整分腿结果。
```

- [ ] **Step 2: Run the complete test suite**

Run:

```powershell
python -m pytest -q
```

Expected: every test PASS with zero failures.

- [ ] **Step 3: Run Ruff and patch validation**

Run:

```powershell
python -m ruff check .
git diff --check
```

Expected: Ruff prints `All checks passed!`; `git diff --check` exits zero, allowing only Git's Windows line-ending notices.

- [ ] **Step 4: Commit documentation**

```powershell
git add README.md
git commit -m "docs: update strategy detail workflow"
```

- [ ] **Step 5: Inspect final branch state**

Run:

```powershell
git status --short
git log --oneline -5
```

Expected: clean status and separate commits for the design, page defaults, inline detail buttons, and README update.
