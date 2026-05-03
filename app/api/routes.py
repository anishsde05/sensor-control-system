"""
app/api/routes.py  —  All REST API endpoints (fixed Request injection)
"""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException, Header, Request, status
from fastapi.responses import Response
import structlog

from app.models.sensor import (
    SensorReading, SensorReadingBatch, SystemStatus,
    ManualOverrideRequest, ControlDecision, HealthResponse,
    WindowState, SensorStatus
)
from config.settings import settings

log = structlog.get_logger(__name__)

router = APIRouter(prefix=settings.API_PREFIX)


# ── Auth dependency ───────────────────────────────────────────────

def require_api_key(x_api_key: str = Header(...)):
    if x_api_key != settings.API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )


# ═══════════════════════════════════════════════════════════════
#  Health & System
# ═══════════════════════════════════════════════════════════════

@router.get("/health", response_model=HealthResponse, tags=["System"])
async def health_check():
    """Liveness check — no auth required."""
    return HealthResponse(
        status="ok",
        services={"api": "ok", "rules_engine": "ok", "actuator": "ok"}
    )


@router.get("/status", response_model=SystemStatus, tags=["System"])
async def system_status(
    request: Request,
    _: str = Depends(require_api_key),
):
    engine    = request.app.state.decision_engine
    state_mgr = request.app.state.state_manager

    return SystemStatus(
        app_version=settings.APP_VERSION,
        uptime_seconds=engine.uptime_seconds,
        window_state=engine.window_state,
        last_decision=engine.last_decision,
        last_snapshot=engine.last_snapshot,
        active_rules=len(request.app.state.rules_engine.rules),
        sensor_health=await state_mgr.health(),
        total_decisions=engine.total_decisions,
        total_commands_sent=engine.total_commands,
    )


@router.get("/metrics", tags=["System"])
async def prometheus_metrics():
    from app.monitoring.metrics import get_metrics_text
    data, content_type = get_metrics_text()
    return Response(content=data, media_type=content_type)


# ═══════════════════════════════════════════════════════════════
#  Sensor Ingestion
# ═══════════════════════════════════════════════════════════════

@router.post(
    "/sensors/reading",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Sensors"],
)
async def ingest_sensor_reading(
    reading: SensorReading,
    request: Request,
    _: str = Depends(require_api_key),
):
    """Ingest a single sensor reading."""
    state_mgr = request.app.state.state_manager
    await state_mgr.ingest(reading)

    from app.monitoring.metrics import sensor_readings_total, sensor_value_gauge
    sensor_readings_total.labels(
        sensor_type=reading.sensor_type.value,
        sensor_id=reading.sensor_id,
    ).inc()
    sensor_value_gauge.labels(
        sensor_type=reading.sensor_type.value,
        unit=reading.unit.value,
    ).set(reading.value)

    return {"accepted": True, "reading_id": reading.reading_id}


@router.post(
    "/sensors/readings/batch",
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Sensors"],
)
async def ingest_sensor_batch(
    batch: SensorReadingBatch,
    request: Request,
    _: str = Depends(require_api_key),
):
    """Ingest multiple sensor readings in one request."""
    state_mgr = request.app.state.state_manager
    from app.monitoring.metrics import sensor_readings_total, sensor_value_gauge

    for reading in batch.readings:
        await state_mgr.ingest(reading)
        sensor_readings_total.labels(
            sensor_type=reading.sensor_type.value,
            sensor_id=reading.sensor_id,
        ).inc()
        sensor_value_gauge.labels(
            sensor_type=reading.sensor_type.value,
            unit=reading.unit.value,
        ).set(reading.value)

    return {"accepted": True, "count": len(batch.readings)}


@router.get("/sensors/snapshot", tags=["Sensors"])
async def get_sensor_snapshot(
    request: Request,
    _: str = Depends(require_api_key),
):
    return await request.app.state.state_manager.snapshot()


@router.get("/sensors/health", tags=["Sensors"])
async def get_sensor_health(
    request: Request,
    _: str = Depends(require_api_key),
):
    return await request.app.state.state_manager.health()


# ═══════════════════════════════════════════════════════════════
#  Decisions
# ═══════════════════════════════════════════════════════════════

@router.get("/decisions/latest", response_model=ControlDecision, tags=["Decisions"])
async def get_latest_decision(
    request: Request,
    _: str = Depends(require_api_key),
):
    decision = request.app.state.decision_engine.last_decision
    if not decision:
        raise HTTPException(status_code=404, detail="No decisions made yet")
    return decision


@router.post("/decisions/trigger", response_model=ControlDecision, tags=["Decisions"])
async def trigger_decision(
    request: Request,
    _: str = Depends(require_api_key),
):
    """Manually trigger an immediate evaluation cycle."""
    engine = request.app.state.decision_engine
    await engine._evaluate_and_dispatch()
    return engine.last_decision


# ═══════════════════════════════════════════════════════════════
#  Rules
# ═══════════════════════════════════════════════════════════════

@router.get("/rules", tags=["Rules"])
async def list_rules(
    request: Request,
    _: str = Depends(require_api_key),
):
    return {"rules": request.app.state.rules_engine.get_rules_summary()}


# ═══════════════════════════════════════════════════════════════
#  Actuator & Window Control
# ═══════════════════════════════════════════════════════════════

@router.get("/window/state", tags=["Window"])
async def get_window_state(
    request: Request,
    _: str = Depends(require_api_key),
):
    return {"window_state": request.app.state.decision_engine.window_state}


@router.post("/window/override", tags=["Window"])
async def manual_override(
    req: ManualOverrideRequest,
    request: Request,
    _: str = Depends(require_api_key),
):
    engine = request.app.state.decision_engine
    from app.monitoring.metrics import active_manual_override
    await engine.apply_manual_override(req)
    active_manual_override.set(1)
    return {"applied": True, "action": req.action, "operator": req.operator}


@router.delete("/window/override", tags=["Window"])
async def clear_override(
    request: Request,
    _: str = Depends(require_api_key),
):
    engine = request.app.state.decision_engine
    from app.monitoring.metrics import active_manual_override
    await engine.clear_manual_override()
    active_manual_override.set(0)
    return {"cleared": True}


@router.get("/window/commands/history", tags=["Window"])
async def command_history(
    request: Request,
    _: str = Depends(require_api_key),
):
    return {"commands": request.app.state.actuator.command_history}


# ═══════════════════════════════════════════════════════════════
#  Alerts
# ═══════════════════════════════════════════════════════════════

@router.get("/alerts/history", tags=["Monitoring"])
async def alert_history(
    request: Request,
    _: str = Depends(require_api_key),
):
    return {"alerts": request.app.state.alert_dispatcher.alert_history}