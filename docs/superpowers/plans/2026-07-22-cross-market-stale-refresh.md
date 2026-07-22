# Cross-Market Stale Snapshot Refresh Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep expired but synchronized order-book snapshots visible in the diagnostic comparison list, while adding a deduplicated asynchronous refresh API, automatic page-entry refresh, and a manual refresh button.

**Architecture:** `CrossMarketMonitor` remains the single owner of in-memory discovery, books, refresh concurrency and freshness metadata. A new non-blocking refresh entry point shares one refresh gate with the existing timer, preserves the last successful snapshot on upstream failure, and exposes refresh/snapshot state through `GET /health`; FastAPI adds a read-only `POST /api/v1/refresh`, and Streamlit triggers it once per session plus on button clicks. Strict opportunities continue to require the 90-second TTL, while diagnostic comparisons require synchronized books but may be stale and are labelled with their age.

**Tech Stack:** Python 3.12, dataclasses, threading, FastAPI, httpx, Streamlit, pandas, pytest, Streamlit AppTest, Ruff.

---

## File map

- Modify `src/polymarket_dashboard/cross_market/monitor.py`: refresh state, concurrency gate, stale-snapshot preservation, health metadata, and stale comparison classification.
- Modify `src/polymarket_dashboard/cross_market/server.py`: asynchronous refresh endpoint serialization.
- Modify `src/polymarket_dashboard/cross_market/page.py`: API client POST support, entry refresh, refresh button, status messages, and stale columns/warnings.
- Modify `tests/test_cross_market_monitor.py`: stale comparison, preserved snapshot, refresh state, forced discovery and concurrency tests.
- Modify `tests/test_cross_market_api.py`: refresh endpoint and expanded health/API contract tests.
- Modify `tests/test_cross_market_page.py`: client POST, session-once refresh, button, refresh state and stale-row tests.
- Modify `README.md`: document stale diagnostic rows and refresh behavior.
- Modify `.agents/skills/compare-polymarket-sxbet/SKILL.md`: keep stale rows explicitly non-actionable.
- Modify `.agents/skills/compare-polymarket-sxbet/references/api-and-calculation.md`: record the strict-versus-diagnostic freshness contract.

### Task 1: Model synchronized stale snapshots without weakening strict opportunities

**Files:**
- Modify: `src/polymarket_dashboard/cross_market/monitor.py:100-430`
- Test: `tests/test_cross_market_monitor.py:154-380`

- [ ] **Step 1: Write failing stale-classification tests**

Add tests that age a valid `BookSnapshot` by 91 seconds and assert that strict opportunities remain empty while diagnostic comparisons retain one row with explicit age metadata:

```python
def test_stale_snapshot_is_comparison_only_with_age_metadata():
    item = snapshot(
        kickoff=NOW + timedelta(hours=2),
        observed_at=NOW - timedelta(seconds=91),
    )
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW - timedelta(seconds=91))

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW) == []
    rows = monitor.comparisons(capital_usdc=D("100"), now=NOW)

    assert len(rows) == 1
    assert rows[0].is_stale is True
    assert rows[0].snapshot_age_seconds == 91
```

Add a regression that a four-book timestamp skew above 10 seconds is excluded from both lists even if stale comparisons are allowed:

```python
def test_stale_comparisons_still_reject_unsynchronized_books():
    item = snapshot(kickoff=NOW + timedelta(hours=2), observed_at=NOW - timedelta(minutes=3))
    item = replace(item, sx_two=book("sx", "Under", "0.50", NOW - timedelta(seconds=160)))
    monitor = CrossMarketMonitor(FakeSource([item]))
    monitor.refresh(now=NOW - timedelta(minutes=3))

    assert monitor.comparisons(capital_usdc=D("100"), now=NOW) == []
```

- [ ] **Step 2: Run the tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py::test_stale_snapshot_is_comparison_only_with_age_metadata tests/test_cross_market_monitor.py::test_stale_comparisons_still_reject_unsynchronized_books
```

Expected: FAIL because stale comparisons are currently filtered by `_is_fresh` and `Opportunity` lacks `is_stale` and `snapshot_age_seconds`.

- [ ] **Step 3: Implement synchronized-versus-fresh predicates and metadata**

Extend `Opportunity`:

```python
@dataclass(frozen=True, slots=True)
class Opportunity:
    # existing fields remain unchanged
    observed_at: datetime
    snapshot_age_seconds: int
    is_stale: bool
    evidence: MatchEvidence
```

Split freshness checks:

```python
@staticmethod
def _is_synchronized(item: BookSnapshot, *, now: datetime) -> bool:
    times = item.observed_times
    return (
        len(times) == 4
        and max(times) - min(times) <= timedelta(seconds=10)
        and all(value <= now for value in times)
    )

@classmethod
def _is_fresh(cls, item: BookSnapshot, *, now: datetime) -> bool:
    return cls._is_synchronized(item, now=now) and all(
        now - value <= BOOK_TTL for value in item.observed_times
    )
```

Pass `now` into `_build_opportunity`, compute age from the newest of the four synchronized observations, and make `comparisons` require `_is_synchronized` rather than `_is_fresh`. Only suppress a strict positive market from comparisons when that item is currently fresh. Let `detail` return synchronized stale rows so expanded diagnostic rows remain usable, with the same stale warning metadata.

- [ ] **Step 4: Run focused monitor tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py
```

Expected: all monitor tests pass; existing strict stale test still proves the main list remains empty.

- [ ] **Step 5: Commit Task 1**

```powershell
git add src/polymarket_dashboard/cross_market/monitor.py tests/test_cross_market_monitor.py
git commit -m "feat: expose stale diagnostic comparisons"
```

### Task 2: Preserve the last successful snapshot and coordinate refreshes

**Files:**
- Modify: `src/polymarket_dashboard/cross_market/monitor.py:130-490`
- Test: `tests/test_cross_market_monitor.py`

- [ ] **Step 1: Write failing refresh-state and preservation tests**

Extend `FakeSource` with blocking events and add tests for failure preservation and a single in-flight refresh:

```python
def test_failed_refresh_preserves_last_successful_snapshot_as_stale_comparison():
    source = FakeSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)
    monitor.refresh(now=NOW)
    source.fail_fetch = True

    monitor.refresh(now=NOW + timedelta(seconds=91))

    assert monitor.opportunities(capital_usdc=D("100"), now=NOW + timedelta(seconds=91)) == []
    assert len(monitor.comparisons(capital_usdc=D("100"), now=NOW + timedelta(seconds=91))) == 1
    health = monitor.health(now=NOW + timedelta(seconds=91))
    assert health.status == "degraded"
    assert health.refresh_state == "failed"
    assert "orderbook unavailable" in health.errors[0]


def test_async_refresh_deduplicates_an_in_flight_request():
    source = BlockingSource([snapshot(kickoff=NOW + timedelta(hours=2))])
    monitor = CrossMarketMonitor(source)

    first = monitor.start_refresh(now=NOW, trigger="manual", force_discovery=True)
    source.started.wait(timeout=1)
    second = monitor.start_refresh(now=NOW, trigger="manual", force_discovery=True)

    assert first.result == "started"
    assert second.result == "already_running"
    source.release.set()
    assert monitor.wait_for_refresh(timeout=2)
```

Add a forced-discovery assertion: a manual start must call discovery even when the cached discovery is less than five minutes old.

- [ ] **Step 2: Run the new tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py -k "failed_refresh_preserves or async_refresh_deduplicates or manual_refresh_forces"
```

Expected: FAIL because refresh failure currently clears `_items`, and no asynchronous refresh/state API exists.

- [ ] **Step 3: Implement one refresh gate and explicit state**

Add immutable public state:

```python
@dataclass(frozen=True, slots=True)
class RefreshRequest:
    result: str
    refresh_state: str


@dataclass(frozen=True, slots=True)
class HealthStatus:
    # existing fields remain
    refresh_state: str
    refresh_trigger: str | None
    refresh_started_at: datetime | None
    refresh_completed_at: datetime | None
    last_successful_refresh_at: datetime | None
    snapshot_age_seconds: int | None
    snapshot_stale: bool
```

Add a `Lock` dedicated to refresh ownership, state fields protected by the existing `RLock`, and refactor the current refresh body into `_perform_refresh(current, force_discovery)`. Both `refresh()` and `start_refresh()` must acquire the same refresh gate non-blockingly. `start_refresh()` creates one daemon `Thread`; `refresh()` runs synchronously for tests and the timer. A `wait_for_refresh(timeout)` helper joins only the manual worker for deterministic tests.

On failure, keep `_items`, `_discovery`, `_last_discovery_at`, and `_last_successful_refresh_at`; update `_errors`, attempt/completion times, and `refresh_state="failed"`. On success, atomically replace books, clear or replace errors with current partial errors, and record `refresh_state="succeeded"`.

Compute health from the supplied `now`: fresh healthy data is `ok`; stale retained data, current refresh with retained data, or errors with retained data is `degraded`; failure without any successful snapshot is `error`.

- [ ] **Step 4: Run monitor tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py
```

Expected: all monitor tests pass, including the existing 5-minute discovery cadence and 60-second `run_forever` behavior.

- [ ] **Step 5: Commit Task 2**

```powershell
git add src/polymarket_dashboard/cross_market/monitor.py tests/test_cross_market_monitor.py
git commit -m "feat: coordinate cross-market refresh state"
```

### Task 3: Add the read-only refresh API

**Files:**
- Modify: `src/polymarket_dashboard/cross_market/server.py:60-105`
- Test: `tests/test_cross_market_api.py`

- [ ] **Step 1: Write failing API contract tests**

Add a test that posts twice while a blocking refresh is active and verifies serialization of the refresh and health fields:

```python
def test_refresh_endpoint_starts_once_and_exposes_refresh_status():
    monitor = BlockingMonitor()
    app = create_app(monitor, start_background=False, clock=lambda: NOW)

    with TestClient(app) as client:
        first = client.post("/api/v1/refresh", params={"trigger": "manual"})
        second = client.post("/api/v1/refresh", params={"trigger": "manual"})
        health = client.get("/health")

    assert first.json()["result"] == "started"
    assert second.json()["result"] == "already_running"
    assert health.json()["refresh_state"] == "running"
```

Extend the opportunity API test to assert `snapshot_age_seconds` and `is_stale` are serialized for comparison rows.

- [ ] **Step 2: Run API tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_api.py
```

Expected: FAIL with HTTP 405/404 for `POST /api/v1/refresh` and missing stale fields.

- [ ] **Step 3: Implement `POST /api/v1/refresh`**

Add a constrained trigger and forward it to the monitor:

```python
from typing import Literal

@app.post("/api/v1/refresh")
def refresh(
    trigger: Annotated[Literal["manual", "page_entry"], Query()] = "manual",
) -> JSONResponse:
    request = monitor.start_refresh(
        now=clock(),
        trigger=trigger,
        force_discovery=True,
    )
    return JSONResponse(_serialize(request))
```

Keep this endpoint read-only and non-blocking. Do not add a wallet, credentials, persistence, or order action.

- [ ] **Step 4: Run API and monitor tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_api.py tests/test_cross_market_monitor.py
```

Expected: both suites pass.

- [ ] **Step 5: Commit Task 3**

```powershell
git add src/polymarket_dashboard/cross_market/server.py tests/test_cross_market_api.py
git commit -m "feat: add asynchronous refresh endpoint"
```

### Task 4: Add page-entry refresh, manual refresh, and stale-data UX

**Files:**
- Modify: `src/polymarket_dashboard/cross_market/page.py:30-390`
- Test: `tests/test_cross_market_page.py`

- [ ] **Step 1: Write failing client and row-formatting tests**

Extend the protocol/fake API and assert POST parameters:

```python
api.refresh(trigger="manual")
assert requests[-1].method == "POST"
assert requests[-1].url.path == "/api/v1/refresh"
assert requests[-1].url.params["trigger"] == "manual"
```

Add stale row expectations:

```python
item = opportunity("stale")
item["is_stale"] = True
item["snapshot_age_seconds"] = 185
row = comparison_rows([item])[0]
assert row["数据状态"] == "已过期"
assert row["快照年龄"] == "3分 5秒"
```

- [ ] **Step 2: Write failing Streamlit interaction tests**

Use an AppTest script whose fake API stores refresh calls in `st.session_state`. Assert the first run calls `page_entry` once, a normal rerun does not call it again, and clicking the unique “立即刷新” button adds one `manual` call:

```python
app = AppTest.from_string(REFRESH_SCRIPT).run()
assert app.session_state["refresh_calls"] == ["page_entry"]

app.run()
assert app.session_state["refresh_calls"] == ["page_entry"]

app.button[0].click().run()
assert app.session_state["refresh_calls"] == ["page_entry", "manual"]
```

Add page-state tests for `refresh_state="running"`, for a failed refresh with retained comparisons, and for the explicit stale-data warning.

- [ ] **Step 3: Run page tests and verify RED**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py
```

Expected: FAIL because the client has no POST method, the protocol has no refresh operation, and the page has no refresh controls or stale columns.

- [ ] **Step 4: Implement the client and page controls**

Add `_post()` and `refresh(trigger)` to `CrossMarketApiClient` and `OpportunityApi`. In `render_cross_market_page`, use a namespaced session key to request `page_entry` exactly once, render one compact “立即刷新” button beside the capital control, and store a concise result message for the next render.

Update `_render_live_snapshot` so an `error` with no snapshot still stops, while `degraded` or `failed` with retained snapshot continues to render comparisons. Display refresh state, last successful time and snapshot age. Update `comparison_rows` with deterministic formatting:

```python
def _age_text(seconds: int) -> str:
    minutes, remaining = divmod(max(0, seconds), 60)
    return f"{minutes}分 {remaining}秒" if minutes else f"{remaining}秒"
```

Add `数据状态` and `快照年龄` columns. If any comparison is stale, show a warning that the rows are historical snapshots and cannot be treated as executable prices. Change the empty text to report that no synchronized, fully fillable comparison exists, rather than conflating depth and freshness.

- [ ] **Step 5: Run page tests and verify GREEN**

Run:

```powershell
python -m pytest -q tests/test_cross_market_page.py
```

Expected: all client, formatting, empty/error, auto-refresh and button tests pass.

- [ ] **Step 6: Commit Task 4**

```powershell
git add src/polymarket_dashboard/cross_market/page.py tests/test_cross_market_page.py
git commit -m "feat: add cross-market refresh controls"
```

### Task 5: Document, verify, merge, restart, and smoke-test

**Files:**
- Modify: `README.md`
- Modify: `.agents/skills/compare-polymarket-sxbet/SKILL.md`
- Modify: `.agents/skills/compare-polymarket-sxbet/references/api-and-calculation.md`

- [ ] **Step 1: Update operator documentation**

Document `POST /api/v1/refresh`, one-refresh-at-a-time behavior, automatic entry refresh, stale diagnostic rows, retained in-memory snapshots, and the invariant that strict opportunities never use stale prices.

- [ ] **Step 2: Run focused verification**

Run:

```powershell
python -m pytest -q tests/test_cross_market_monitor.py tests/test_cross_market_api.py tests/test_cross_market_page.py
python -m ruff check src/polymarket_dashboard/cross_market tests/test_cross_market_monitor.py tests/test_cross_market_api.py tests/test_cross_market_page.py
```

Expected: all focused tests pass and Ruff reports `All checks passed!`.

- [ ] **Step 3: Run full verification and Skill validation**

Run:

```powershell
python -m pytest -q
python -m ruff check .
python C:\Users\ranxn\.codex\skills\.system\skill-creator\scripts\quick_validate.py .agents/skills/compare-polymarket-sxbet
git diff --check
```

Expected: the full suite passes, Ruff is clean, the Skill is valid, and `git diff --check` emits no errors.

- [ ] **Step 4: Commit documentation**

```powershell
git add README.md .agents/skills/compare-polymarket-sxbet/SKILL.md .agents/skills/compare-polymarket-sxbet/references/api-and-calculation.md
git commit -m "docs: explain stale comparison refresh"
```

- [ ] **Step 5: Merge to local `main` and re-run tests**

Follow `AGENTS.md`: fast-forward or merge the completed feature branch into local `main` only after all required checks pass, preserve unrelated user changes, then run `python -m pytest -q` and `python -m ruff check .` again on merged `main`.

- [ ] **Step 6: Restart the local services and run read-only smoke tests**

Restart only the verified launcher/backend/frontend processes for this repository. Verify:

```text
GET  http://127.0.0.1:8765/health
POST http://127.0.0.1:8765/api/v1/refresh?trigger=manual
GET  http://127.0.0.1:8765/api/v1/opportunities?capital_usdc=100
GET  http://127.0.0.1:8501/
```

Acceptance evidence must show that a second refresh request reports `already_running`, health exposes refresh/snapshot state, stale comparisons remain visible after TTL expiry when a last successful snapshot exists, strict opportunities remain empty for stale books, and the frontend returns HTTP 200.
