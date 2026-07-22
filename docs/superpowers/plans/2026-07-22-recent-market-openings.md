# Recent Market Openings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a default Streamlit page listing football and esports matches whose official root market first accepted orders within the last three hours.

**Architecture:** Extend the existing official Gamma client with bounded markets pagination, normalize and aggregate the returned markets in a Streamlit-independent discovery module, then render a cached one-minute live view in its own page module. Keep all state in memory and surface API failures instead of falling back to old data.

**Tech Stack:** Python 3.11, httpx, dataclasses, pandas, Streamlit 1.48+, pytest, Ruff

---

### Task 1: Official Gamma recent-market pagination

**Files:**
- Modify: `src/polymarket_dashboard/api.py`
- Modify: `tests/test_cross_market_clients.py`

- [ ] **Step 1: Write failing client tests**

Add tests that use `httpx.MockTransport` to require this public interface:

```python
markets = client.list_markets_opened_since(
    "100350",
    cutoff=NOW - timedelta(hours=3),
)
```

Assert requests use `/markets`, `limit=100`, offsets `0` then `100`,
`order=acceptingOrdersTimestamp`, `ascending=false`, `closed=false`, the supplied
`tag_id`, and `related_tags=true`. Return one page inside the window followed by an older
record and assert the older record is excluded and pagination stops. Add separate tests
for an inclusive cutoff, a repeated page raising `RuntimeError`, a non-list response
raising `ValueError`, and timestamps increasing despite descending order raising
`ValueError`.

- [ ] **Step 2: Verify the tests fail for the missing method**

Run:

```powershell
python -m pytest tests/test_cross_market_clients.py -k "markets_opened_since" -v
```

Expected: failures reporting that `GammaClient` has no `list_markets_opened_since`.

- [ ] **Step 3: Implement bounded offset pagination**

Add an aware-datetime parser local to `api.py` and implement:

```python
def list_markets_opened_since(
    self,
    tag_id: str,
    *,
    cutoff: datetime,
) -> list[dict[str, Any]]:
    """List official markets ordered by accepting-orders time down to cutoff."""
```

Validate that `cutoff` is timezone-aware, request 100 records per page, preserve malformed
timestamp records so the discovery layer can audit them, validate non-increasing valid
timestamps across page boundaries, stop immediately after the first valid timestamp older
than the inclusive cutoff, and detect a repeated page by its ordered market-ID signature.
Use the existing `_get` request/retry path so failures remain visible.

- [ ] **Step 4: Run the focused client tests**

```powershell
python -m pytest tests/test_cross_market_clients.py -k "markets_opened_since" -v
```

Expected: all selected tests pass.

- [ ] **Step 5: Commit the client slice**

```powershell
git add src/polymarket_dashboard/api.py tests/test_cross_market_clients.py
git commit -m "feat: query recently opened Gamma markets"
```

### Task 2: Recent match discovery and aggregation

**Files:**
- Create: `src/polymarket_dashboard/recent_openings.py`
- Create: `tests/test_recent_openings.py`

- [ ] **Step 1: Write failing discovery tests**

Define a fake official client exposing `get_tag_by_slug`,
`list_markets_opened_since`, and `get_event_by_id`. Drive this desired API:

```python
result = discover_recent_openings(client, now=NOW)
assert result.cutoff == NOW - timedelta(hours=3)
assert [match.event_id for match in result.matches] == ["root-new", "root-older"]
```

Cover the inclusive cutoff, timestamps after `now`, missing timestamps, inactive/closed/
non-order-book/non-accepting markets, football child `parentEventId` aggregation, esports
root aggregation, duplicate markets across tag results, a root whose earliest opening is
older than the window, root opening-time calculation, ignored-record counting, official
competition fallback, official URL construction, and opening-time/Event-ID sorting.
Assert transport exceptions propagate while a 404-style `None` root increments the ignored
count without returning a partial match.

- [ ] **Step 2: Verify the tests fail for the missing module**

```powershell
python -m pytest tests/test_recent_openings.py -v
```

Expected: collection fails because `polymarket_dashboard.recent_openings` does not exist.

- [ ] **Step 3: Implement immutable models and discovery**

Create:

```python
@dataclass(frozen=True, slots=True)
class RecentOpening:
    event_id: str
    title: str
    slug: str
    sports: tuple[str, ...]
    competition: str
    opened_at: datetime
    kickoff: datetime | None
    recent_market_count: int
    market_types: tuple[str, ...]
    liquidity: float

    @property
    def url(self) -> str:
        return f"https://polymarket.com/event/{self.slug}"

@dataclass(frozen=True, slots=True)
class RecentOpeningResult:
    observed_at: datetime
    cutoff: datetime
    matches: tuple[RecentOpening, ...]
    ignored_records: int
```

Expose `discover_recent_openings(client: RecentOpeningGammaClient, *, now: datetime,
window: timedelta = timedelta(hours=3)) -> RecentOpeningResult` as the single discovery
entry point.

Resolve the official `soccer` and `esports` tag IDs, filter candidates by official trading
flags and the exact time interval, canonicalize through `parentEventId`, reload each root,
derive its earliest root-market accepting timestamp, and create deterministic immutable
results. Prefer `eventMetadata.league`, then the first Series title, then `seriesSlug` for
competition text. Reject roots without an official slug because every row requires a link.

- [ ] **Step 4: Run and refactor with tests green**

```powershell
python -m pytest tests/test_recent_openings.py -v
python -m ruff check src/polymarket_dashboard/recent_openings.py tests/test_recent_openings.py
```

Expected: all tests and Ruff checks pass.

- [ ] **Step 5: Commit the discovery slice**

```powershell
git add src/polymarket_dashboard/recent_openings.py tests/test_recent_openings.py
git commit -m "feat: aggregate recent match openings"
```

### Task 3: Default live Streamlit page

**Files:**
- Create: `src/polymarket_dashboard/recent_openings_page.py`
- Create: `tests/test_recent_openings_page.py`
- Modify: `src/polymarket_dashboard/app.py`
- Modify: `tests/test_cross_market_page.py`

- [ ] **Step 1: Write failing page and navigation tests**

Use `streamlit.testing.v1.AppTest` with a fake discovery client. Require a `最新开盘`
navigation option at index zero and call:

```python
render_recent_openings_page(fake_client, now_provider=lambda: NOW)
```

Assert both sports are selected by default, the four summary metrics and list columns are
visible, official links use the root slug, filtering hides the other sport, the refresh
button exists, and empty results show a composed information state. Make the client raise
and assert a visible error with no dataframe from an older successful result.

- [ ] **Step 2: Verify the page tests fail**

```powershell
python -m pytest tests/test_recent_openings_page.py tests/test_cross_market_page.py -k "recent or page_options" -v
```

Expected: failure because the page module and navigation option do not exist.

- [ ] **Step 3: Implement the page and app routing**

Create an asymmetric, left-aligned header using the existing Geist/Satoshi, slate, and
teal visual language. Use one-minute `st.cache_data` keyed by a session refresh nonce and
a `st.fragment(run_every=60)` live region so filter reruns reuse the current in-memory
snapshot while expiry or manual refresh calls Gamma again. Render loading through the
existing Streamlit status behavior, four unboxed metrics, a compact wide dataframe with a
`LinkColumn`, and dedicated empty/error states. Format all displayed times in
`Asia/Shanghai`; render numbers with monospaced-friendly formatting and no decorative
icons or emoji.

Insert `最新开盘` first in `PAGE_OPTIONS` and route it before the football-only header and
detail browser. Preserve every existing page path.

- [ ] **Step 4: Run focused UI tests and Ruff**

```powershell
python -m pytest tests/test_recent_openings_page.py tests/test_cross_market_page.py tests/test_app.py -v
python -m ruff check src/polymarket_dashboard/recent_openings_page.py src/polymarket_dashboard/app.py tests/test_recent_openings_page.py
```

Expected: all commands pass.

- [ ] **Step 5: Commit the page slice**

```powershell
git add src/polymarket_dashboard/recent_openings_page.py src/polymarket_dashboard/app.py tests/test_recent_openings_page.py tests/test_cross_market_page.py
git commit -m "feat: add recent openings dashboard"
```

### Task 4: Verification and integration

**Files:**
- Modify: `README.md`

- [ ] **Step 1: Document the default page and official time definition**

Add a short README feature bullet stating that the default page lists one row per football
or esports match whose root market first accepted orders in the last three hours, refreshes
every minute, and never persists this live discovery data.

- [ ] **Step 2: Run complete verification**

```powershell
python -m pytest
python -m ruff check .
git diff --check main...HEAD
```

Expected: the complete test suite passes, Ruff reports no errors, and diff check is clean.

- [ ] **Step 3: Commit documentation or final fixes**

```powershell
git add README.md
git commit -m "docs: describe recent market discovery"
```

Skip the commit only if README required no change.

- [ ] **Step 4: Merge the verified feature branch into local main**

```powershell
git switch main
git merge --no-ff codex/recent-market-openings
```

Expected: merge succeeds without overwriting unrelated user changes; `git status --short`
is empty and `main` contains all feature commits.
