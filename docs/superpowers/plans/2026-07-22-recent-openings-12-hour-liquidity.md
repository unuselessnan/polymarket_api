# Recent Openings 12-Hour Liquidity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show qualifying openings from the last twelve hours and order them by liquidity descending.

**Architecture:** Change the window and ordering in the Streamlit-independent discovery service. Keep the page as a presentation layer that preserves service order, and update all visible time-window and ordering copy.

**Tech Stack:** Python 3.12, pytest, Streamlit AppTest, Ruff.

---

### Task 1: Specify the domain behavior

**Files:**
- Modify: `tests/test_recent_openings.py`
- Modify: `src/polymarket_dashboard/recent_openings.py`

- [ ] **Step 1: Write the failing twelve-hour-window test**

Add a candidate and root Event opened eleven hours before `NOW`, call
`discover_recent_openings(client, now=NOW)`, and assert the cutoff is
`NOW - timedelta(hours=12)` and the Event is returned.

- [ ] **Step 2: Run the window test and verify RED**

Run: `python -m pytest -p no:cacheprovider tests/test_recent_openings.py::test_default_discovery_window_includes_prior_twelve_hours -q`

Expected: FAIL because the current default cutoff is three hours.

- [ ] **Step 3: Set the default window to twelve hours**

Change:

```python
DEFAULT_WINDOW = timedelta(hours=12)
```

- [ ] **Step 4: Write and run the failing liquidity-order test**

Create Events whose liquidity and opening times conflict, then assert order is liquidity
descending, opening time descending, Event ID ascending. Run the single test and expect
the current newest-first order to fail.

- [ ] **Step 5: Implement deterministic liquidity ordering**

Use stable sorts in reverse tie priority:

```python
matches.sort(key=lambda item: item.event_id)
matches.sort(key=lambda item: item.opened_at, reverse=True)
matches.sort(key=lambda item: item.liquidity, reverse=True)
```

- [ ] **Step 6: Run all discovery tests**

Run: `python -m pytest -p no:cacheprovider tests/test_recent_openings.py -q`

Expected: PASS.

### Task 2: Update visible page behavior and documentation

**Files:**
- Modify: `tests/test_recent_openings_page.py`
- Modify: `src/polymarket_dashboard/recent_openings_page.py`
- Modify: `README.md`
- Modify: `docs/superpowers/specs/2026-07-22-recent-market-openings-design.md`

- [ ] **Step 1: Write the failing page-copy test**

Assert the rendered hero contains `12:00:00`, the empty state says `最近 12 小时`, and
the hero ordering copy says `流动性优先`. Run the focused test and expect failure against
the three-hour/newest-first copy.

- [ ] **Step 2: Update page copy**

Replace the three-hour hero, empty state, and explanatory sentences with twelve-hour
language, and replace `最新开盘优先` with `流动性优先`.

- [ ] **Step 3: Update documentation**

Describe the twelve-hour inclusive window and liquidity-descending ordering in README
and the existing recent-openings design document.

- [ ] **Step 4: Run focused UI tests and Ruff**

Run:

```text
python -m pytest -p no:cacheprovider tests/test_recent_openings_page.py tests/test_recent_openings.py -q
python -m ruff check .
```

Expected: PASS and no lint errors.

### Task 3: Verify and integrate

**Files:**
- Verify all modified source, test, and documentation files.

- [ ] **Step 1: Run the complete test suite**

Run from the feature worktree:

`python -m pytest -p no:cacheprovider --basetemp ..\..\T5 -q`

Expected: all tests pass.

- [ ] **Step 2: Commit the feature**

Stage only the recent-opening source, tests, README, and two design/plan updates. Commit
with `feat: rank twelve-hour openings by liquidity`.

- [ ] **Step 3: Merge into local main and verify again**

Fast-forward or merge the verified feature branch into local `main`, then rerun the full
test suite and Ruff from `main`.
