# Match Window and Chart Navigation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Limit CLOB history and Plotly display to one hour before kickoff through the official final whistle, then add bounded mouse-pan and keyboard-arrow navigation.

**Architecture:** Keep time-window calculation in `dashboard.py` so the network request and chart share one UTC interval. Keep figure layout in `chart.py`, and isolate HTML/JavaScript keyboard behavior in a new `interactive_chart.py` module. The Streamlit page only coordinates these units and handles a pre-match empty window without issuing a CLOB request.

**Tech Stack:** Python 3.11, Streamlit 1.59, Plotly 6.9, pytest, Streamlit AppTest, vanilla JavaScript embedded through `streamlit.components.v1.html`.

---

## File map

- Modify `src/polymarket_dashboard/dashboard.py`: calculate the approved match-centric UTC history window.
- Modify `src/polymarket_dashboard/chart.py`: default to mouse pan and constrain the x-axis to the loaded lifecycle.
- Create `src/polymarket_dashboard/interactive_chart.py`: generate and render focusable Plotly HTML with bounded arrow-key panning.
- Modify `src/polymarket_dashboard/app.py`: pass root-match timestamps, skip invalid pre-match requests, and render the interactive chart.
- Modify `tests/test_dashboard.py`: closed, live, fallback, and not-yet-open window behavior.
- Modify `tests/test_chart.py`: pan mode and x-axis bounds.
- Create `tests/test_interactive_chart.py`: generated HTML and keyboard contract.
- Modify `tests/test_app.py`: chart navigation hint remains visible in the Streamlit page.
- Modify `README.md`: document the shortened data interval and navigation controls.

## Task 1: Match-centric history window

**Files:**
- Modify: `tests/test_dashboard.py`
- Modify: `src/polymarket_dashboard/dashboard.py`
- Modify: `src/polymarket_dashboard/app.py`

- [ ] **Step 1: Write failing window tests**

Replace the existing lifecycle expectation and add live/fallback cases using the public helper:

```python
window = history_window(
    exact,
    selected_market_ids=("0-0", "1-2"),
    now=datetime(2026, 7, 17, tzinfo=UTC),
    kickoff=datetime(2026, 7, 5, 20, tzinfo=UTC),
    finished=datetime(2026, 7, 5, 22, 4, 23, tzinfo=UTC),
    match_closed=True,
)
assert window == (
    int(datetime(2026, 7, 5, 19, tzinfo=UTC).timestamp()),
    int(datetime(2026, 7, 5, 22, 4, 23, tzinfo=UTC).timestamp()),
)
```

Add a live test with `match_closed=False` and assert the end equals `now`. Add a missing-root-time test and assert it falls back to the selected markets' earliest `startDate` and latest `closedTime`. Add a pre-match test where `now` is earlier than kickoff minus one hour and assert the helper returns `None`.

- [ ] **Step 2: Run focused tests and verify RED**

Run:

```powershell
python -m pytest tests/test_dashboard.py -q
```

Expected: failures because `history_window` does not accept the new root-match arguments and still returns the market creation-to-close interval.

- [ ] **Step 3: Implement the minimal calculation**

Change the helper signature and logic:

```python
def history_window(
    group: EventGroup,
    *,
    selected_market_ids: tuple[str, ...],
    now: datetime,
    kickoff: datetime | None = None,
    finished: datetime | None = None,
    match_closed: bool | None = None,
) -> tuple[int, int] | None:
    selected = [market for market in group.markets if market.id in set(selected_market_ids)]
    if not selected:
        raise ValueError("请至少选择一个盘口")
    starts = [market.start_time for market in selected if market.start_time is not None]
    closes = [market.closed_time for market in selected if market.closed_time is not None]
    match_start = kickoff or group.start_time
    start = match_start - timedelta(hours=1) if match_start else min(starts) if starts else now
    is_closed = group.closed if match_closed is None else match_closed
    end = (finished or group.finished_time or max(closes) if closes else now) if is_closed else now
    if end <= start:
        return None
    return int(start.timestamp()), int(end.timestamp())
```

Use explicit parentheses in the final implementation so the fallback order is unambiguous.

Update `app.py` to pass `match.root_event.start_time`, `match.root_event.finished_time`, and `match.root_event.closed`. If the helper returns `None`, create an empty `HistoryFetchResult`, show an informational message, and do not call `history_loader`.

- [ ] **Step 4: Run focused tests and verify GREEN**

Run `python -m pytest tests/test_dashboard.py tests/test_app.py -q` and expect all focused tests to pass.

## Task 2: Bounded Plotly mouse pan

**Files:**
- Modify: `tests/test_chart.py`
- Modify: `src/polymarket_dashboard/chart.py`

- [ ] **Step 1: Write the failing layout assertions**

Extend the existing chart test:

```python
assert figure.layout.dragmode == "pan"
assert figure.layout.xaxis.minallowed.isoformat() == "2026-07-01T18:00:00+08:00"
assert figure.layout.xaxis.maxallowed.isoformat() == "2026-07-06T06:15:43+08:00"
assert figure.layout.xaxis.fixedrange is False
```

- [ ] **Step 2: Run the focused chart test and verify RED**

Run `python -m pytest tests/test_chart.py -q` and expect the new `dragmode` or bounds assertion to fail.

- [ ] **Step 3: Add the minimal layout configuration**

Set `dragmode="pan"` at layout level. When both lifecycle values exist, keep `xaxis.range` and also set `xaxis.minallowed`, `xaxis.maxallowed`, and `xaxis.fixedrange=False` to the same Asia/Shanghai bounds.

- [ ] **Step 4: Run the focused chart test and verify GREEN**

Run `python -m pytest tests/test_chart.py -q` and expect it to pass.

## Task 3: Focusable arrow-key Plotly component

**Files:**
- Create: `tests/test_interactive_chart.py`
- Create: `src/polymarket_dashboard/interactive_chart.py`
- Modify: `src/polymarket_dashboard/app.py`
- Modify: `tests/test_app.py`

- [ ] **Step 1: Write failing HTML contract tests**

Test a wished-for pure function `build_interactive_chart_html(figure, chart_id)`:

```python
html = build_interactive_chart_html(figure, "probability-chart")
assert 'id="probability-chart"' in html
assert "tabindex" in html
assert "ArrowLeft" in html
assert "ArrowRight" in html
assert "0.1" in html
assert "Plotly.relayout" in html
assert "event.preventDefault()" in html
```

Also assert that an invalid chart ID containing spaces raises `ValueError`, preventing HTML/JavaScript identifier injection.

- [ ] **Step 2: Run the component test and verify RED**

Run `python -m pytest tests/test_interactive_chart.py -q` and expect import failure because the module does not exist.

- [ ] **Step 3: Implement the HTML generator and renderer**

Create a focused module with:

```python
CHART_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")

def build_interactive_chart_html(figure: go.Figure, chart_id: str) -> str:
    if not CHART_ID.fullmatch(chart_id):
        raise ValueError("chart_id 必须是安全的 HTML 标识符")
    script = """
const plot = document.getElementById('{plot_id}');
plot.setAttribute('tabindex', '0');
plot.setAttribute('aria-label', '概率折线图；使用左右方向键平移时间轴');
plot.addEventListener('pointerdown', () => plot.focus());
plot.addEventListener('keydown', (event) => {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
  event.preventDefault();
  const axis = plot._fullLayout.xaxis;
  const start = new Date(axis.range[0]).getTime();
  const end = new Date(axis.range[1]).getTime();
  const minimum = new Date(plot.layout.xaxis.minallowed).getTime();
  const maximum = new Date(plot.layout.xaxis.maxallowed).getTime();
  const delta = (end - start) * 0.1 * (event.key === 'ArrowLeft' ? -1 : 1);
  let nextStart = start + delta;
  let nextEnd = end + delta;
  if (nextStart < minimum) { nextEnd += minimum - nextStart; nextStart = minimum; }
  if (nextEnd > maximum) { nextStart -= nextEnd - maximum; nextEnd = maximum; }
  Plotly.relayout(plot, {'xaxis.range': [new Date(nextStart), new Date(nextEnd)]});
});
"""
    return figure.to_html(
        full_html=False,
        include_plotlyjs="cdn",
        div_id=chart_id,
        post_script=script,
        config={"displaylogo": False, "scrollZoom": True, "responsive": True},
    )
```

Add `render_interactive_chart` that passes this HTML to `components.html(..., height=660, scrolling=False)`. Replace `st.plotly_chart` in `app.py`, and add the caption `点击图表后可使用 ← / → 平移；滚轮缩放，左键拖动。`.

- [ ] **Step 4: Run component and AppTest tests and verify GREEN**

Run `python -m pytest tests/test_interactive_chart.py tests/test_app.py -q` and expect all tests to pass.

## Task 4: Documentation and end-to-end verification

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Update README**

State that the app requests only the official one-minute points from kickoff minus one hour through `finishedTimestamp`. Document click-to-focus, arrow-key 10% pan, wheel zoom, left-button drag, and bounded navigation.

- [ ] **Step 2: Run full automated verification**

Run:

```powershell
python -m pytest -q
python -m ruff check .
python -m compileall -q src tests
```

Expected: all tests pass, Ruff reports `All checks passed!`, and compileall exits 0.

- [ ] **Step 3: Run real API acceptance**

Resolve `gameId=90086997`, discover 8 groups/233 markets, fetch the 17 exact-score series with the new window, and assert the returned CLOB timestamps fall between kickoff minus one hour and `finishedTimestamp`.

- [ ] **Step 4: Browser acceptance**

Use the existing local Streamlit server. Load `90086997`, verify 17 traces, confirm the x-axis starts one hour before kickoff and ends at final whistle, zoom with the wheel, drag left/right, focus the graph, press both arrow keys, and confirm navigation never crosses the two bounds.

## Git note

The repository has no initial `HEAD`. Do not create the first commit, stage unrelated files, or fabricate a merge base during this plan. Leave all implementation changes visible in the existing `codex/polymarket-dashboard` working tree unless the user separately authorizes repository initialization.
