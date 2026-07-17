# Percent-Only Hover Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Plotly hover show only the nearest point's one-decimal percentage, without time, curve name, or the word “概率”.

**Architecture:** This is a presentation-only change in the existing figure builder. The test inspects Plotly's real trace and layout objects, so no mocks or new modules are needed.

**Tech Stack:** Python 3.11, Plotly 6.9, pytest.

---

### Task 1: Simplify probability hover

**Files:**
- Modify: `tests/test_chart.py`
- Modify: `src/polymarket_dashboard/chart.py`

- [ ] **Step 1: Write the failing assertions**

Extend `test_build_probability_figure_uses_percent_shanghai_time_and_match_markers`:

```python
assert figure.data[0].hovertemplate == "%{y:.1f}%<extra></extra>"
assert "%{x}" not in figure.data[0].hovertemplate
assert "概率" not in figure.data[0].hovertemplate
assert figure.layout.hovermode == "closest"
assert figure.layout.yaxis.title.text == "隐含概率"
```

- [ ] **Step 2: Run the focused test and verify RED**

Run:

```powershell
python -m pytest tests/test_chart.py -q
```

Expected: failure showing the existing template contains the curve name, x timestamp, and “概率”, while layout uses `x unified`.

- [ ] **Step 3: Implement the minimal display change**

In `build_probability_figure`, set:

```python
hovertemplate="%{y:.1f}%<extra></extra>"
```

and change the layout value to:

```python
hovermode="closest"
```

Do not change `yaxis.title`, trace data, or time-axis configuration.

- [ ] **Step 4: Run focused and full verification**

Run:

```powershell
python -m pytest tests/test_chart.py -q
python -m pytest -q
python -m ruff check .
```

Expected: all tests pass and Ruff reports `All checks passed!`.

- [ ] **Step 5: Browser acceptance**

Refresh the local Streamlit app, load `90086997`, hover one curve, and verify the visible hover text is only a value such as `16.1%`. Confirm the left y-axis title still reads “隐含概率”.

## Git note

The repository has no initial `HEAD`. Do not create the first commit or stage files during this task.
