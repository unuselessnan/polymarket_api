#!/usr/bin/env python3
"""Scan official Polymarket and SX Bet football books without persisting data."""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any


def _repository_root() -> Path:
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "pyproject.toml").is_file():
            return candidate
    raise RuntimeError("could not locate the project root")


ROOT = _repository_root()
sys.path.insert(0, str(ROOT / "src"))

from polymarket_dashboard.cross_market.monitor import CrossMarketMonitor  # noqa: E402
from polymarket_dashboard.cross_market.source import OfficialCrossMarketSource  # noqa: E402


def _positive_decimal(value: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("must be a decimal number") from error
    if not parsed.is_finite() or parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an integer") from error
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compare official Polymarket and SX Bet football order books."
    )
    parser.add_argument("--capital-usdc", type=_positive_decimal, default=Decimal("100"))
    parser.add_argument("--window-hours", type=_positive_decimal, default=Decimal("24"))
    parser.add_argument("--interval", type=_positive_integer, default=60)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    return parser.parse_args(argv)


def _json_default(value: Any) -> str:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"cannot serialize {value.__class__.__name__}")


def _payload(monitor: CrossMarketMonitor, capital: Decimal) -> dict[str, Any]:
    health = monitor.health()
    opportunities = monitor.opportunities(capital_usdc=capital)
    return {
        "health": asdict(health),
        "capital_usdc": capital.quantize(Decimal("0.01")),
        "opportunities": [asdict(item) for item in opportunities],
    }


def _print_text(payload: dict[str, Any]) -> None:
    health = payload["health"]
    print(
        f"status={health['status']} opportunities={len(payload['opportunities'])} "
        f"rejections={health['rejection_count']}"
    )
    for error in health["errors"]:
        print(f"ERROR: {error}", file=sys.stderr)
    if not payload["opportunities"]:
        print("No executable positive opportunity passed every strict rule.")
        return
    for item in payload["opportunities"]:
        print(
            f"{item['kickoff'].isoformat()} | {item['match_title']} | "
            f"{item['market_label']} | {item['direction']} | "
            f"stakes {item['yes_leg']['stake']}/{item['no_leg']['stake']} USDC | "
            f"worst {item['worst_profit']} USDC ({item['roi_percent']}%)"
        )


def _scan(monitor: CrossMarketMonitor, capital: Decimal, *, as_json: bool) -> int:
    monitor.refresh()
    payload = _payload(monitor, capital)
    if as_json:
        print(json.dumps(payload, default=_json_default, ensure_ascii=False))
    else:
        _print_text(payload)
    return 2 if payload["health"]["status"] == "error" else 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    monitor = CrossMarketMonitor(
        OfficialCrossMarketSource(),
        window=timedelta(hours=float(args.window_hours)),
    )
    if not args.watch:
        return _scan(monitor, args.capital_usdc, as_json=args.as_json)
    try:
        while True:
            _scan(monitor, args.capital_usdc, as_json=args.as_json)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
