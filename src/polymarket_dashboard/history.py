"""Fetch and normalize one-minute CLOB price histories."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from .models import MarketSeries, PricePoint


class BatchHistoryClient(Protocol):
    def get_batch_price_history(
        self,
        token_ids: list[str],
        *,
        start_ts: int,
        end_ts: int,
        fidelity: int,
    ) -> dict[str, list[dict[str, Any]]]: ...


@dataclass(frozen=True, slots=True)
class HistoryFetchResult:
    histories: dict[str, tuple[PricePoint, ...]]
    failures: dict[str, str]
    failed_batches: int = 0


def _chunks(values: list[str], size: int = 20):
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def fetch_price_histories(
    series: list[MarketSeries],
    *,
    start_ts: int,
    end_ts: int,
    fidelity: int,
    client: BatchHistoryClient,
) -> HistoryFetchResult:
    """Fetch selected histories in stable batches of at most twenty tokens."""
    histories: dict[str, tuple[PricePoint, ...]] = {}
    failures: dict[str, str] = {}
    failed_batches = 0
    token_ids = list(dict.fromkeys(item.token_id for item in series))
    for token_batch in _chunks(token_ids):
        try:
            raw_histories = client.get_batch_price_history(
                token_batch,
                start_ts=start_ts,
                end_ts=end_ts,
                fidelity=fidelity,
            )
        except Exception as error:  # noqa: BLE001 - preserve other successful batches
            failed_batches += 1
            message = str(error) or error.__class__.__name__
            failures.update(dict.fromkeys(token_batch, message))
            continue
        for token_id in token_batch:
            histories[token_id] = tuple(
                PricePoint(
                    timestamp_utc=datetime.fromtimestamp(int(point["t"]), tz=UTC),
                    probability=float(point["p"]),
                )
                for point in raw_histories.get(token_id, [])
            )
    return HistoryFetchResult(
        histories=histories,
        failures=failures,
        failed_batches=failed_batches,
    )
