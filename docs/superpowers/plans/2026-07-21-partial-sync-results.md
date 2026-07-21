# Partial Sync Results Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent a completed historical token failure from triggering a full automatic refresh that can clear all otherwise valid backtest results.

**Architecture:** Keep synchronization and per-match exclusion unchanged. Narrow the Streamlit auto-refresh predicate to open matches only, while preserving visible API diagnostics and manual resynchronization.

**Tech Stack:** Python 3.11+, Streamlit, pytest, Ruff

---

### Task 1: Lock down partial-failure refresh behavior

**Files:**
- Modify: `tests/test_strategy_page.py`
- Modify: `src/polymarket_dashboard/strategy_page.py:318-324`

- [ ] **Step 1: Write the failing predicate test**

Change the expectation so historical API failures alone do not arm automatic refresh:

```python
def test_auto_retry_is_reserved_for_open_matches():
    assert not _needs_auto_retry(_sync_report(price_failures=1), open_matches=0)
    assert not _needs_auto_retry(_sync_report(trade_failures=1), open_matches=0)
    assert _needs_auto_retry(_sync_report(), open_matches=1)
```

- [ ] **Step 2: Write the failing Streamlit regression test**

Use the existing strategy-page script fixture with `failed_tokens=1`, advance `strategy_last_auto_sync` past 55 seconds, rerun the page, and assert the service call count stays at one while metrics and the official API failure notice remain visible.

- [ ] **Step 3: Run the focused tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py -k "auto_retry or partial_failure"
```

Expected: failure because `_needs_auto_retry` currently returns true for failed tokens.

- [ ] **Step 4: Implement the minimal predicate change**

```python
def _needs_auto_retry(report: SyncReport, *, open_matches: int) -> bool:
    del report
    return open_matches > 0
```

- [ ] **Step 5: Run focused tests and verify GREEN**

Run the focused command again and confirm all selected tests pass.

- [ ] **Step 6: Run full verification**

```powershell
python -m pytest -q
python -m ruff check .
git diff --check
```

- [ ] **Step 7: Commit**

```powershell
git add src/polymarket_dashboard/strategy_page.py tests/test_strategy_page.py docs/superpowers
git commit -m "fix: retain partial sync results"
```

