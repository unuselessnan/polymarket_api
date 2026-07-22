# SX Bet Exact Market Links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace SX Bet API lookup links with official website deep links that open the exact football event, market type, and market hash.

**Architecture:** Build the website URL once while converting official SX Bet catalog records into canonical markets. The existing canonical-market-to-order-book-to-result pipeline will carry that URL unchanged to tables, CSV export, and detail buttons.

**Tech Stack:** Python 3.11+, pytest, Ruff, Streamlit, official SX Bet HTTP API

---

### Task 1: Specify exact website routes with failing discovery tests

**Files:**
- Modify: `tests/test_cross_market_discovery.py:104-165`

- [ ] **Step 1: Replace the API URL assertion with exact deep-link assertions**

Add assertions for the event entry and all three supported market families:

```python
assert catalog.events[0].market_url == "https://sx.bet/soccer/uefa-champions-league"
assert by_id["sx-home"].market_url == (
    "https://sx.bet/soccer/uefa-champions-league/1X2/"
    "L1/TEAM_ONE_1X2/sx-home"
)
assert by_id["sx-total"].market_url == (
    "https://sx.bet/soccer/uefa-champions-league/game-lines/"
    "L1/OVER_UNDER/sx-total"
)
assert by_id["sx-spread"].market_url == (
    "https://sx.bet/soccer/uefa-champions-league/game-lines/"
    "L1/SPREAD/sx-spread"
)
```

- [ ] **Step 2: Add 1X2 target and Unicode slug coverage**

Add this focused test:

```python
def test_sx_catalog_builds_all_1x2_website_routes():
    base = {
        "status": "ACTIVE",
        "sportXeventId": "L2",
        "sportId": 5,
        "gameTime": int((NOW + timedelta(hours=4)).timestamp()),
        "teamOneName": "Austria Wien",
        "teamTwoName": "Rapid Wien",
        "leagueLabel": "Bundesliga Österreich",
        "outcomeVoidName": "NO_GAME",
        "type": 1,
    }
    catalog = parse_sx_catalog(
        [
            {
                **base,
                "marketHash": "sx-home",
                "outcomeOneName": "Austria Wien",
                "outcomeTwoName": "Not Austria Wien",
            },
            {
                **base,
                "marketHash": "sx-draw",
                "outcomeOneName": "Tie",
                "outcomeTwoName": "Not tie",
            },
            {
                **base,
                "marketHash": "sx-away",
                "outcomeOneName": "Rapid Wien",
                "outcomeTwoName": "Not Rapid Wien",
            },
        ],
        start_time=NOW,
        end_time=NOW + timedelta(hours=24),
    )

    urls = {market.proposition: market.market_url for market in catalog.markets}
    prefix = "https://sx.bet/soccer/bundesliga-%C3%B6sterreich/1X2/L2"
    assert urls == {
        "home_win": f"{prefix}/TEAM_ONE_1X2/sx-home",
        "draw": f"{prefix}/TIE_1X2/sx-draw",
        "away_win": f"{prefix}/TEAM_TWO_1X2/sx-away",
    }
```

- [ ] **Step 3: Run the tests and verify RED**

Run:

```powershell
python -m pytest tests/test_cross_market_discovery.py::test_sx_catalog_parses_binary_moneyline_totals_and_home_spread tests/test_cross_market_discovery.py::test_sx_catalog_builds_all_1x2_website_routes -q
```

Expected: FAIL because production still returns `https://api.sx.bet/markets/find?...` and the event still returns `https://sx.bet/`.

- [ ] **Step 4: Commit the failing tests**

```powershell
git add -- tests/test_cross_market_discovery.py
git commit -m "test: require exact SX Bet website links"
```

### Task 2: Generate official SX Bet website links in discovery

**Files:**
- Modify: `src/polymarket_dashboard/cross_market/discovery.py:205-310`
- Test: `tests/test_cross_market_discovery.py`

- [ ] **Step 1: Add URL path encoding and route helpers**

Import `quote` from `urllib.parse`, then add:

```python
def _sx_slug(value: Any) -> str:
    normalized = str(value or "").strip().casefold().replace(" ", "-")
    return quote(normalized, safe="-_()")


def _sx_league_url(payload: dict[str, Any]) -> str:
    league_slug = _sx_slug(payload.get("leagueLabel"))
    if not league_slug:
        return "https://sx.bet/soccer"
    return f"https://sx.bet/soccer/{league_slug}"


def _sx_market_url(payload: dict[str, Any], *, proposition: str) -> str:
    base = _sx_league_url(payload)
    league_slug = _sx_slug(payload.get("leagueLabel"))
    if not league_slug:
        return base
    event_id = quote(str(payload.get("sportXeventId") or ""), safe="")
    market_hash = quote(str(payload.get("marketHash") or ""), safe="")
    type_id = int(payload.get("type") or 0)
    if type_id == 1:
        target = {
            "home_win": "TEAM_ONE_1X2",
            "draw": "TIE_1X2",
            "away_win": "TEAM_TWO_1X2",
        }.get(proposition)
        bet_group = "1X2"
    elif type_id == 2:
        target = "OVER_UNDER"
        bet_group = "game-lines"
    elif type_id == 3:
        target = "SPREAD"
        bet_group = "game-lines"
    else:
        target = None
        bet_group = ""
    if not event_id or not market_hash or not target:
        return base
    return f"{base}/{bet_group}/{event_id}/{target}/{market_hash}"
```

- [ ] **Step 2: Use the helpers at the canonical boundaries**

Set the event URL with:

```python
market_url=_sx_league_url(representative),
```

Set each canonical market URL with:

```python
market_url=_sx_market_url(item, proposition=proposition),
```

- [ ] **Step 3: Run discovery tests and verify GREEN**

Run:

```powershell
python -m pytest tests/test_cross_market_discovery.py -q
```

Expected: all discovery tests pass.

- [ ] **Step 4: Run cross-market regression tests**

Run:

```powershell
$crossMarketTests = rg --files tests -g 'test_cross_market_*.py'
python -m pytest $crossMarketTests -q
```

Expected: all cross-market tests pass; no table, CSV, or monitor change is required because they already preserve `market_url`.

- [ ] **Step 5: Commit the implementation**

```powershell
git add -- src/polymarket_dashboard/cross_market/discovery.py
git commit -m "fix: link exact SX Bet markets"
```

### Task 3: Verify, integrate, restart, and smoke-test

**Files:**
- Verify only: repository test and lint configuration

- [ ] **Step 1: Run the complete automated checks**

Run:

```powershell
python -m pytest -q
python -m ruff check .
git diff --check main...HEAD
```

Expected: pytest passes, Ruff reports `All checks passed!`, and diff check prints nothing.

- [ ] **Step 2: Read one current official SX Bet football record**

Run this read-only smoke check:

```powershell
@'
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd() / "src"))

from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlparse

from polymarket_dashboard.cross_market.clients import SxBetClient
from polymarket_dashboard.cross_market.discovery import parse_sx_catalog

start = datetime.now(UTC)
end = start + timedelta(hours=24)
payloads = SxBetClient().list_active_football_markets(start_time=start, end_time=end)
if not payloads:
    print("SX Bet currently has no football markets in the next 24 hours")
else:
    catalog = parse_sx_catalog(payloads, start_time=start, end_time=end)
    market = catalog.markets[0]
    source = next(item for item in payloads if item["marketHash"] == market.market_id)
    parsed = urlparse(market.market_url)
    assert parsed.netloc == "sx.bet"
    assert quote(str(source["sportXeventId"]), safe="") in parsed.path
    assert quote(str(source["marketHash"]), safe="") in parsed.path
    print(market.market_url)
'@ | python -
```

Expected: print one `https://sx.bet/soccer/...` URL or an explicit no-current-market message; never use cached or persisted market data.

- [ ] **Step 3: Merge the verified branch into local main**

```powershell
git switch main
git merge --no-ff codex/fix-sxbet-market-links
```

Expected: the merge succeeds without discarding unrelated changes.

- [ ] **Step 4: Restart the local backend and Streamlit service**

Resolve the exact process IDs and command lines first:

```powershell
$listenerPids = Get-NetTCPConnection -State Listen |
    Where-Object { $_.LocalPort -in 8501, 8765 } |
    Select-Object -ExpandProperty OwningProcess -Unique
Get-CimInstance Win32_Process |
    Where-Object { $_.ProcessId -in $listenerPids } |
    Select-Object ProcessId, ParentProcessId, CommandLine
```

After confirming they are this project's Uvicorn and Streamlit children, stop only those IDs. Start the existing launcher hidden from the repository root:

```powershell
$stdout = Join-Path $env:TEMP 'polymarket-cross-market.stdout.log'
$stderr = Join-Path $env:TEMP 'polymarket-cross-market.stderr.log'
Start-Process -FilePath python -ArgumentList 'scripts/run_cross_market.py' `
    -WorkingDirectory (Get-Location).Path -WindowStyle Hidden `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr
```

Poll `http://127.0.0.1:8765/health` and `http://127.0.0.1:8501/_stcore/health` until both return HTTP 200.

- [ ] **Step 5: Verify the local page data contract**

Run one analysis from `http://127.0.0.1:8501/` when current matched markets exist, or inspect the API result contract when there are no matches. Confirm any SX Bet result link begins with `https://sx.bet/soccer/`, contains an event ID and target market, and never begins with `https://api.sx.bet/`.
