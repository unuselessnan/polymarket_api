"""One-command launcher for the local cross-market monitor."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from polymarket_dashboard.cross_market.launcher import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
