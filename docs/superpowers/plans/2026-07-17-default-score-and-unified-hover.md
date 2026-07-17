# Default Score Selection and Unified Hover Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Default exact-score charts to six requested scorelines and add a time-free unified hover panel with a vertical guide and home/away team headings.

**Architecture:** Keep score-selection policy in `dashboard.py`, keep Plotly presentation and title parsing in `chart.py`, and let `app.py` wire the resolved match title and initial Streamlit state into those helpers. Use Plotly-native unified hover so legend visibility, pan, zoom, and existing keyboard navigation continue to work together.

**Tech Stack:** Python 3.11+, Streamlit, Plotly 6.9, pytest, Streamlit AppTest, Ruff

---

### Task 1: Exact-score default selection policy

**Files:**
- Modify: `tests/test_dashboard.py`
- Modify: `src/polymarket_dashboard/dashboard.py`

- [ ] **Step 1: Write failing selection-policy tests**

Add imports and tests covering target scores, input order, partial availability, fallback, and non-exact markets:

```python
from polymarket_dashboard.dashboard import default_selected_market_ids


def test_default_exact_score_selection_uses_requested_available_scores_in_api_order():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [
            market("1-2", "soccer_exact_score", 1),
            market("0-1", "soccer_exact_score", 1),
            market("2-0", "soccer_exact_score", 1),
            market("0-0", "soccer_exact_score", 1),
            market("3-3", "soccer_exact_score", 1),
        ],
    )

    assert default_selected_market_ids(exact.markets, "soccer_exact_score") == (
        "0-1",
        "2-0",
        "0-0",
    )


def test_default_exact_score_selection_falls_back_when_no_score_is_recognized():
    exact = group(
        "654635",
        "Brazil vs. Norway - Exact Score",
        [market("Any Other Score", "soccer_exact_score", 1)],
    )

    assert default_selected_market_ids(exact.markets, "soccer_exact_score") == (
        "Any Other Score",
    )


def test_default_selection_keeps_all_non_exact_markets():
    totals = group(
        "654700",
        "Brazil vs. Norway - Totals",
        [market("Over 2.5", "totals", 1), market("Under 2.5", "totals", 1)],
    )

    assert default_selected_market_ids(totals.markets, "totals") == (
        "Over 2.5",
        "Under 2.5",
    )
```

- [ ] **Step 2: Run tests and confirm the missing helper fails**

Run:

```powershell
python -m pytest tests/test_dashboard.py -q
```

Expected: collection fails because `default_selected_market_ids` is not defined.

- [ ] **Step 3: Implement the minimal pure helper**

Add to `dashboard.py`:

```python
import re

from .models import EventGroup, MarketInfo, MarketSeries

EXACT_SCORE_PATTERN = re.compile(r"\b(\d+)\s*-\s*(\d+)\b")
DEFAULT_EXACT_SCORES = frozenset({(0, 0), (0, 1), (1, 0), (1, 1), (2, 0), (0, 2)})


def default_selected_market_ids(
    markets: tuple[MarketInfo, ...], market_type: str
) -> tuple[str, ...]:
    available = tuple(market.id for market in markets)
    if market_type != "soccer_exact_score":
        return available
    selected = tuple(
        market.id
        for market in markets
        if (match := EXACT_SCORE_PATTERN.search(market.label)) is not None
        and (int(match.group(1)), int(match.group(2))) in DEFAULT_EXACT_SCORES
    )
    return selected or available
```

- [ ] **Step 4: Run the focused tests**

Run:

```powershell
python -m pytest tests/test_dashboard.py -q
```

Expected: all dashboard tests pass.

### Task 2: Unified hover and team headings

**Files:**
- Modify: `tests/test_chart.py`
- Modify: `src/polymarket_dashboard/chart.py`

- [ ] **Step 1: Update the chart test to specify the new behavior**

Pass `match_title="Brazil vs. Norway"` to `build_probability_figure` and replace the old closest-hover assertions with:

```python
assert figure.data[0].hovertemplate == "1-2&nbsp;&nbsp;%{y:.1f}%<extra></extra>"
assert "%{x}" not in figure.data[0].hovertemplate
assert "概率" not in figure.data[0].hovertemplate
assert figure.layout.hovermode == "x unified"
assert figure.layout.hoverdistance == 50
assert figure.layout.xaxis.showspikes is True
assert figure.layout.xaxis.spikemode == "across"
assert figure.layout.xaxis.spikesnap == "cursor"
assert figure.layout.xaxis.unifiedhovertitle.text == "\N{ZERO WIDTH SPACE}"
assert [annotation.text for annotation in figure.layout.annotations] == [
    "Brazil",
    "Norway",
]
```

Add a degradation test:

```python
def test_build_probability_figure_omits_team_headings_for_unparseable_title():
    figure = build_probability_figure(
        [],
        HistoryFetchResult(histories={}, failures={}),
        kickoff=None,
        finished=None,
        match_title="Unparseable title",
    )

    assert all(
        annotation.text not in {"Unparseable title"}
        for annotation in figure.layout.annotations
    )
```

- [ ] **Step 2: Run the chart tests and confirm they fail**

Run:

```powershell
python -m pytest tests/test_chart.py -q
```

Expected: assertions fail because hover mode is still `closest`, spikes and team annotations are absent, and the trace label is not included in the hover template.

- [ ] **Step 3: Implement score-label formatting and match-title parsing**

Add to `chart.py`:

```python
import re

SCORE_LABEL_PATTERN = re.compile(r"\b(\d+)\s*-\s*(\d+)\b")
VERSUS_PATTERN = re.compile(r"\s+vs\.?\s+", re.IGNORECASE)


def _hover_label(item: MarketSeries) -> str:
    if item.market_type == "soccer_exact_score":
        match = SCORE_LABEL_PATTERN.search(item.label)
        if match is not None:
            return f"{match.group(1)}-{match.group(2)}"
    return item.label


def _match_teams(title: str | None) -> tuple[str, str] | None:
    if not title:
        return None
    parts = VERSUS_PATTERN.split(title, maxsplit=1)
    if len(parts) != 2:
        return None
    home = parts[0].strip()
    away = re.split(r"\s+-\s+", parts[1], maxsplit=1)[0].strip()
    if not home or not away:
        return None
    return home, away
```

Extend the figure signature with `match_title: str | None = None`. Set each trace hover template to:

```python
hovertemplate=f"{_hover_label(item)}&nbsp;&nbsp;%{{y:.1f}}%<extra></extra>"
```

- [ ] **Step 4: Configure unified hover, the spike line, and team annotations**

Add these x-axis properties:

```python
"showspikes": True,
"spikemode": "across",
"spikesnap": "cursor",
"spikedash": "dash",
"spikecolor": "#334155",
"spikethickness": 1,
"unifiedhovertitle": {"text": "\N{ZERO WIDTH SPACE}"},
```

Update the layout to `hovermode="x unified"`, `hoverdistance=50`, and increase the top margin. Use a zero-width space instead of an empty unified-hover title because Plotly treats the empty string as a request for the default X value. If `_match_teams(match_title)` succeeds, add two paper-coordinate annotations at `(0, 1.08)` and `(1, 1.08)` with left/right anchors and no arrows.

- [ ] **Step 5: Run chart and interactive-chart regression tests**

Run:

```powershell
python -m pytest tests/test_chart.py tests/test_interactive_chart.py -q
```

Expected: all tests pass; existing arrow navigation assertions remain unchanged.

### Task 3: Wire the policy and match title into Streamlit

**Files:**
- Modify: `tests/test_app.py`
- Modify: `src/polymarket_dashboard/app.py`

- [ ] **Step 1: Expand the AppTest fixture and write failing assertions**

Create seven exact-score fixture markets: the six requested scores plus `1-2`. Assert that the first render selects only the six requested Market IDs in fixture order, while the existing “全选” action selects all seven.

```python
assert app.multiselect[0].value == [
    "score-0-0",
    "score-0-1",
    "score-1-0",
    "score-1-1",
    "score-2-0",
    "score-0-2",
]
```

- [ ] **Step 2: Run the AppTest and confirm the old all-selected behavior fails**

Run:

```powershell
python -m pytest tests/test_app.py::test_render_dashboard_exposes_group_market_and_selection_controls -q
```

Expected: the initial selection still contains all seven markets.

- [ ] **Step 3: Wire the default helper and match title**

Import `default_selected_market_ids` in `app.py`, then initialize only a missing selection key:

```python
if selection_key not in st.session_state:
    st.session_state[selection_key] = list(
        default_selected_market_ids(markets, selected_type)
    )
```

Pass the resolved main-event title into the chart:

```python
figure = build_probability_figure(
    selected_series,
    result,
    kickoff=match.root_event.start_time,
    finished=match.root_event.finished_time,
    lifecycle_start=lifecycle_start,
    lifecycle_end=lifecycle_end,
    match_title=match.root_event.title,
)
```

- [ ] **Step 4: Run AppTest and the full unit suite**

Run:

```powershell
python -m pytest tests/test_app.py -q
python -m pytest -q
```

Expected: all tests pass.

### Task 4: Static checks, runtime restart, and browser verification

**Files:**
- Modify: `.gitignore`
- Verify: `src/polymarket_dashboard/app.py`

- [ ] **Step 1: Ignore visual-companion session artifacts**

Add this entry to `.gitignore`:

```gitignore
.superpowers/
```

- [ ] **Step 2: Run static verification**

Run:

```powershell
python -m ruff check .
python -m compileall -q src
python -m pytest -q
```

Expected: Ruff exits cleanly, compileall emits no errors, and the complete test suite passes.

- [ ] **Step 3: Restart the Streamlit process**

Resolve the process listening on port 8501, stop only that process, and restart with:

```powershell
python -m streamlit run src/polymarket_dashboard/app.py --server.port 8501
```

Keep the new server running for the user.

- [ ] **Step 4: Verify the real match in the local browser**

Open `http://localhost:8501`, load `90086997`, and confirm:

- the exact-score group is active;
- the multiselect contains only `0-0`, `0-1`, `1-0`, `1-1`, `2-0`, and `0-2` initially;
- six corresponding Plotly traces render when history exists;
- `Brazil` is visible at the chart's upper-left and `Norway` at the upper-right;
- moving the pointer over the plot shows a vertical line and a unified box containing scorelines and percentages, with no time in the box;
- dragging, wheel zoom, legend visibility, and left/right arrow navigation still work.

The repository has no initial Git commit, so execution must not create a partial baseline commit or stage unrelated untracked files.
