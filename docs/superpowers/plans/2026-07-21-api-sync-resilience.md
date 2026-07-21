# Official API Sync Resilience Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prevent Data API saturation from aborting a large historical backtest while excluding failed terminal matches from archives and calculations.

**Architecture:** Keep the 72-match executor, but put a per-client bounded semaphore around Data API request/retry cycles. Convert only `ArchiveCollectionError` futures into explicit match failures; aggregate all successful matches and expose failed-match diagnostics through `SyncReport` and the Streamlit page.

**Tech Stack:** Python 3.12, `httpx`, `concurrent.futures`, Streamlit, pytest, Ruff

---

### Task 1: Bound Data API request concurrency

**Files:**
- Modify: `src/polymarket_dashboard/api.py:15-356`
- Test: `tests/test_api.py`

- [ ] **Step 1: Write the failing concurrency test**

Add a thread-safe fake HTTP client whose `get()` blocks on an event and records `active` and `max_active`. Construct `DataApiClient(http_client=fake, max_concurrent_requests=2)`, call `_get()` from four executor workers, release requests in pairs, and assert `fake.max_active == 2`.

- [ ] **Step 2: Run the test to verify RED**

Run: `python -m pytest tests/test_api.py::test_data_api_client_bounds_concurrent_requests -q`

Expected: FAIL because `DataApiClient.__init__` does not accept `max_concurrent_requests`.

- [ ] **Step 3: Implement the bounded request gate**

In `api.py`, define `DATA_API_MAX_CONCURRENT_REQUESTS = 8`. Validate the constructor argument and store `threading.BoundedSemaphore(max_concurrent_requests)`. Wrap the complete `_request_json_with_retry(...)` call in `with self._request_slots:` so all attempts and backoff for one page remain bounded.

- [ ] **Step 4: Run Data API tests**

Run: `python -m pytest tests/test_api.py -q`

Expected: all tests pass.

- [ ] **Step 5: Commit**

Run: `git add src/polymarket_dashboard/api.py tests/test_api.py && git commit -m "fix: bound Data API request concurrency"`

### Task 2: Isolate terminal archive collection failures

**Files:**
- Modify: `src/polymarket_dashboard/strategy_sync.py:134-193,1151-1344`
- Test: `tests/test_strategy_sync.py`

- [ ] **Step 1: Write the failing isolation test**

Create two terminal match jobs through the existing fixtures and an archive stub whose `load_complete()` returns `None` and whose `load_or_collect()` raises `ArchiveCollectionError("trade API unavailable")` for one match only. Assert `fetch_dataset()` returns the other match, `report.failed_matches == 1`, the failure mentions the affected title, and progress contains one `match_failed` plus final `complete` with all jobs counted.

- [ ] **Step 2: Run the test to verify RED**

Run: `python -m pytest tests/test_strategy_sync.py::test_terminal_archive_collection_failure_excludes_only_failed_match -q`

Expected: FAIL because `ArchiveCollectionError` escapes `future.result()`.

- [ ] **Step 3: Add report fields and future-to-job mapping**

Add `failed_matches: int = 0` and `match_failures: tuple[str, ...] = ()` to `SyncReport`. In `fetch_dataset`, submit futures into a `dict[Future, _MatchSyncJob]`. Catch only `ArchiveCollectionError`; append a sanitized `"{title}：{error}"` message, increment completed count, and publish `match_failed`. Preserve direct propagation for all other exceptions.

- [ ] **Step 4: Aggregate failures without calculation input**

Extend `_merge_reports` to accept failure messages and place them in the returned `SyncReport`. Do not create `_MatchSyncResult` or `MatchBacktestData` for failed jobs. Set final completed progress from `len(jobs)` while preserving `match_total` for catalog display.

- [ ] **Step 5: Run strategy synchronization tests**

Run: `python -m pytest tests/test_strategy_sync.py -q`

Expected: all tests pass, including the existing fatal Gamma detail test.

- [ ] **Step 6: Commit**

Run: `git add src/polymarket_dashboard/strategy_sync.py tests/test_strategy_sync.py && git commit -m "fix: isolate terminal archive collection failures"`

### Task 3: Surface failed matches in the strategy page

**Files:**
- Modify: `src/polymarket_dashboard/strategy_page.py:285-315`
- Test: `tests/test_strategy_page.py`

- [ ] **Step 1: Write the failing page-message tests**

Construct `SyncReport(failed_matches=1, match_failures=("Spain vs. Cabo Verde：timeout",))`. Assert `_sync_caption()` contains `失败比赛 1 场`; assert `_api_failure_message()` mentions the count, states failed data is excluded, and includes the match failure text.

- [ ] **Step 2: Run the tests to verify RED**

Run: `python -m pytest tests/test_strategy_page.py -q`

Expected: the new message assertions fail.

- [ ] **Step 3: Implement visible failure summaries**

Extend `_sync_caption` with the failed-match count. Treat `failed_matches` as an API failure condition and append up to five `match_failures` to `_api_failure_message`, followed by an omitted-count suffix when necessary.

- [ ] **Step 4: Run page tests**

Run: `python -m pytest tests/test_strategy_page.py -q`

Expected: all tests pass.

- [ ] **Step 5: Commit**

Run: `git add src/polymarket_dashboard/strategy_page.py tests/test_strategy_page.py && git commit -m "fix: show per-match synchronization failures"`

### Task 4: Verify, merge, restart, and reproduce

**Files:**
- Review: `docs/superpowers/specs/2026-07-21-api-sync-resilience-design.md`
- Review: `docs/superpowers/plans/2026-07-21-api-sync-resilience.md`

- [ ] **Step 1: Run focused regression tests**

Run: `python -m pytest tests/test_api.py tests/test_strategy_sync.py tests/test_strategy_page.py tests/test_match_archive_service.py -q`

Expected: all tests pass.

- [ ] **Step 2: Run full verification**

Run: `python -m pytest -q`

Expected: all tests pass.

Run: `python -m ruff check .`

Expected: `All checks passed!`

- [ ] **Step 3: Review and integrate**

Inspect `git diff main...HEAD`, ensure only scoped files changed, merge `codex/api-sync-resilience` into local `main` with `--no-ff`, and rerun the full verification on `main`.

- [ ] **Step 4: Restart the Streamlit service**

Resolve the exact listener and launcher process IDs for `127.0.0.1:8501`, stop only those processes, start one hidden persistent launcher from `main`, and confirm the health endpoint responds.

- [ ] **Step 5: Re-run the browser scenario**

In Chrome, select `世界杯（FIFA World Cup）`, custom range `2025-07-21` through `2026-07-21`, exact score `1-1`, outcome `Yes`, take profit `300%`, and click `同步并回测`. Monitor until completion. If a new defect appears, add a failing regression test and repeat the red-green-verification loop rather than stopping.
