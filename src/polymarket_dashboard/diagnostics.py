"""Safe runtime diagnostics that never persist official market data."""

from __future__ import annotations

import logging
import sys
from typing import TextIO

HANDLER_NAME = "polymarket-dashboard-runtime"


def configure_runtime_logging(*, stream: TextIO | None = None) -> None:
    """Enable one terminal handler for package logs without creating log files."""
    package_logger = logging.getLogger("polymarket_dashboard")
    if any(handler.get_name() == HANDLER_NAME for handler in package_logger.handlers):
        return
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.set_name(HANDLER_NAME)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    package_logger.addHandler(handler)
    package_logger.setLevel(logging.INFO)
    package_logger.propagate = False
