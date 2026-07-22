"""Local read-only FastAPI interface for the cross-market monitor."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from threading import Event, Thread
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from .monitor import CrossMarketMonitor


def _serialize(value: Any) -> Any:
    if is_dataclass(value):
        return {field.name: _serialize(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): _serialize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(item) for item in value]
    return value


def create_app(
    monitor: CrossMarketMonitor,
    *,
    start_background: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not start_background:
            yield
            return
        stop_event = Event()
        worker = Thread(
            target=monitor.run_forever,
            args=(stop_event,),
            name="cross-market-monitor",
            daemon=True,
        )
        worker.start()
        try:
            yield
        finally:
            stop_event.set()
            worker.join(timeout=5)

    app = FastAPI(title="Polymarket × SX Bet Monitor", lifespan=lifespan)

    @app.get("/health")
    def health() -> JSONResponse:
        return JSONResponse(_serialize(monitor.health(now=clock())))

    def start_analysis(capital_usdc: Decimal) -> JSONResponse:
        try:
            started = monitor.start_analysis(
                capital_usdc=capital_usdc,
                now=clock(),
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return JSONResponse(_serialize(started))

    @app.post("/api/v1/analysis")
    def analysis(
        capital_usdc: Annotated[Decimal, Query(gt=0)] = Decimal("100"),
    ) -> JSONResponse:
        return start_analysis(capital_usdc)

    @app.post("/api/v1/refresh")
    def refresh(
        capital_usdc: Annotated[Decimal, Query(gt=0)] = Decimal("100"),
        trigger: str = "manual",
    ) -> JSONResponse:
        del trigger
        return start_analysis(capital_usdc)

    @app.get("/api/v1/opportunities")
    def opportunities(
        capital_usdc: Annotated[Decimal, Query(gt=0)] = Decimal("100"),
    ) -> JSONResponse:
        try:
            report = monitor.report(capital_usdc=capital_usdc)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        payload = _serialize(report)
        payload["opportunities"] = payload["profitable"]
        payload["comparisons"] = payload["non_profitable"]
        payload["generated_at"] = payload["completed_at"]
        return JSONResponse(payload)

    @app.get("/api/v1/opportunities/{opportunity_id}")
    def detail(
        opportunity_id: str,
        capital_usdc: Annotated[Decimal, Query(gt=0)] = Decimal("100"),
        yes_stake_usdc: Annotated[Decimal | None, Query(gt=0)] = None,
    ) -> JSONResponse:
        try:
            report = monitor.report(capital_usdc=capital_usdc)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if report.status != "succeeded" or report.capital_mismatch:
            raise HTTPException(
                status_code=409,
                detail="analysis is not complete for the requested capital",
            )
        try:
            item = monitor.detail(
                opportunity_id,
                capital_usdc=capital_usdc,
                yes_stake_usdc=yes_stake_usdc,
                now=clock(),
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if item is None:
            known_ids = {
                opportunity.opportunity_id
                for opportunity in (*report.profitable, *report.non_profitable)
            }
            if yes_stake_usdc is not None and opportunity_id in known_ids:
                raise HTTPException(
                    status_code=422,
                    detail="manual allocation is not fully executable",
                )
            raise HTTPException(status_code=404, detail="opportunity not found")
        return JSONResponse(_serialize(item))

    return app


def default_monitor() -> CrossMarketMonitor:
    from .source import OfficialCrossMarketSource

    return CrossMarketMonitor(OfficialCrossMarketSource())


app = create_app(default_monitor())
