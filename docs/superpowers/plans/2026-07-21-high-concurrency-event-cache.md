# High-Concurrency Event Cache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reuse each successful Gamma event-list response for the rest of the Streamlit session, run up to 72 independent matches concurrently, and keep detailed sync logs collapsed by default.

**Architecture:** `StrategyDataService` owns an in-memory cache keyed by sorted competition IDs and UTC date bounds; both totals discovery and dataset synchronization use the same cache loader. Match workers remain bounded and immutable, while HTTPX pools are sized for the new 72-worker default. Streamlit continues receiving progress only on its main thread and renders the status body collapsed.

**Tech Stack:** Python 3.12, dataclasses, `ThreadPoolExecutor`, HTTPX, Streamlit, pytest, Ruff.

---

### Task 1: Add a session-only Gamma event-list cache

**Files:**
- Modify: `src/polymarket_dashboard/strategy_sync.py:369-420,979-1010`
- Test: `tests/test_strategy_sync.py`
- Test: `tests/test_totals_discovery.py`

- [ ] **Step 1: Write failing tests for same-scope reuse and scope isolation**

Add tests that call `fetch_dataset` twice with the same `BacktestConfig` and assert `len(gamma.event_calls) == 1`, then use a different date range and assert the count becomes two:

```python
def test_fetch_dataset_reuses_event_list_for_same_session_scope():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    selected = BacktestConfig(
        competition_ids=("10188",),
        date_mode="custom",
        start_date=date(2026, 7, 1),
        end_date=date(2026, 7, 31),
    )

    service.fetch_dataset(selected, now=NOW)
    service.fetch_dataset(selected, now=NOW + timedelta(minutes=1))

    assert len(gamma.event_calls) == 1


def test_event_list_cache_is_isolated_by_date_range():
    gamma = FakeGammaClient()
    gamma.events = event_payloads()
    service = StrategyDataService(gamma, empty_history, empty_trades)
    july = BacktestConfig(
        competition_ids=("10188",), date_mode="custom",
        start_date=date(2026, 7, 1), end_date=date(2026, 7, 31),
    )
    june = replace(july, start_date=date(2026, 6, 1), end_date=date(2026, 6, 30))

    service.fetch_dataset(july, now=NOW)
    service.fetch_dataset(june, now=NOW)

    assert len(gamma.event_calls) == 2
```

- [ ] **Step 2: Run the cache tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py -k "reuses_event_list or cache_is_isolated"
```

Expected: the same-scope assertion fails because `list_events_by_series` is currently called twice.

- [ ] **Step 3: Implement the immutable cache loader**

In `strategy_sync.py`, define the cache key and loader:

```python
EventScopeKey = tuple[tuple[str, ...], datetime | None, datetime | None]


def _event_scope_key(
    competition_ids: tuple[str, ...],
    start_time: datetime | None,
    end_time: datetime | None,
) -> EventScopeKey:
    return tuple(sorted(competition_ids)), start_time, end_time
```

Initialize `self._event_groups_by_scope: dict[EventScopeKey, tuple[EventGroup, ...]] = {}` and add:

```python
def _load_event_groups(
    self,
    competition_ids: tuple[str, ...],
    *,
    start_time: datetime | None,
    end_time: datetime | None,
) -> tuple[tuple[EventGroup, ...], bool]:
    key = _event_scope_key(competition_ids, start_time, end_time)
    cached = self._event_groups_by_scope.get(key)
    if cached is not None:
        return cached, True
    payloads = self.gamma_client.list_events_by_series(
        list(competition_ids),
        start_time_min=start_time,
        start_time_max=end_time,
    )
    groups = tuple(EventGroup.from_api(payload) for payload in payloads)
    self._event_groups_by_scope[key] = groups
    return groups, False
```

Only assign the cache after the complete API call and parsing succeeds. Replace direct `list_events_by_series` calls in `discover_totals` and `fetch_dataset` with this loader.

- [ ] **Step 4: Report cache hits without exposing identifiers**

In `fetch_dataset`, emit `catalog` progress before and after the loader so a cache hit produces:

```python
_report_progress(progress, "catalog", "正在读取当前会话赛事列表…")
groups, cache_hit = self._load_event_groups(...)
if cache_hit:
    _report_progress(progress, "catalog_cached", "正在复用当前会话赛事列表…")
```

Keep API failures visible and do not fall back to a different scope or partial list.

- [ ] **Step 5: Add failing-cache and totals-sharing regression tests**

Use a Gamma fake whose first `list_events_by_series` call raises and second succeeds; assert two API calls occur. Add a totals test that runs `discover_totals(scope)` followed by `fetch_dataset(config)` for the same bounds and asserts only one list call.

- [ ] **Step 6: Run cache-focused tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py tests/test_totals_discovery.py
```

Expected: all tests pass.

### Task 2: Raise bounded concurrency and HTTP capacity

**Files:**
- Modify: `src/polymarket_dashboard/strategy_sync.py:369-387,1038-1044`
- Modify: `src/polymarket_dashboard/api.py:15-27`
- Modify: `src/polymarket_dashboard/app.py:435-443`
- Test: `tests/test_strategy_sync.py`
- Test: `tests/test_api.py`
- Test: `tests/test_app.py`

- [ ] **Step 1: Update tests to require the new defaults**

Assert `StrategyDataService.default_max_workers == 72`, a default service has `max_workers == 72`, HTTP limits are exactly 96/72, and `_strategy_service` replaces a cached six-worker instance.

```python
assert service.max_workers == 72
assert all(options["limits"].max_connections == 96 for options in captured)
assert all(options["limits"].max_keepalive_connections == 72 for options in captured)
```

- [ ] **Step 2: Run the default-capacity tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_api.py::test_default_http_clients_size_connection_pools_for_match_concurrency tests/test_app.py::test_strategy_service_captures_api_clients_before_workers_run tests/test_strategy_sync.py::test_strategy_data_service_rejects_non_positive_worker_count
```

Expected: assertions show the current defaults 6, 12, and 6.

- [ ] **Step 3: Implement the 72-worker default and 96-connection pool**

Add module constant `DEFAULT_MAX_WORKERS = 72`, expose it as `StrategyDataService.default_max_workers`, and use it as the constructor default. Create the executor with `max_workers=min(len(jobs), self.max_workers)` when jobs exist. In `api.py`, set:

```python
HTTP_MAX_CONNECTIONS = 96
HTTP_MAX_KEEPALIVE_CONNECTIONS = 72
```

In `_strategy_service`, compare cached services against `StrategyDataService.default_max_workers` instead of hard-coding six so hot reload replaces old instances.

- [ ] **Step 4: Run concurrency and capacity tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_sync.py tests/test_api.py tests/test_app.py
```

Expected: all tests pass, including the configurable two-worker overlap barrier.

### Task 3: Keep synchronization diagnostics collapsed

**Files:**
- Modify: `src/polymarket_dashboard/strategy_page.py:1028-1095`
- Test: `tests/test_strategy_page.py:575-642`

- [ ] **Step 1: Write failing Streamlit status tests**

Extend the successful synchronization AppTest and add a failing service AppTest. Assert status elements remain collapsed:

```python
assert app.get("status")[0].expanded is False
```

Cover initial/running completion and error rendering without changing the visible status label or session-only diagnostics.

- [ ] **Step 2: Run status tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py -k "live_sync_diagnostics or collapsed"
```

Expected: status reports `expanded=True` during running or error state.

- [ ] **Step 3: Keep every status transition collapsed**

Use `expanded=False` for `st.status(...)` and every `sync_status.update(...)` call:

```python
sync_status = st.status(
    "准备从 Polymarket 官方 API 同步…",
    expanded=False,
)
sync_status.update(
    label=event.message,
    state="running",
    expanded=False,
)
```

Keep `sync_status.write(...)` so clicking the collapsed status still reveals logs. The existing “最近一次同步诊断” expander remains `expanded=False`.

- [ ] **Step 4: Run strategy-page tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_strategy_page.py
```

Expected: all tests pass.

### Task 4: Integration verification

**Files:**
- Verify all modified source and test files

- [ ] **Step 1: Run the complete test suite**

```powershell
python -m pytest -q
```

Expected: all tests pass with zero failures.

- [ ] **Step 2: Run static and whitespace checks**

```powershell
python -m ruff check src tests
git diff --check
```

Expected: Ruff prints `All checks passed!`; `git diff --check` exits with no errors.

- [ ] **Step 3: Inspect the final diff for data-contract compliance**

Confirm no SQLite, file cache, pickle, JSON persistence, synthesized prices, changed token mapping, changed `fidelity=1`, or stale-data fallback was introduced. Confirm cache values exist only on the session-owned `StrategyDataService` instance.
