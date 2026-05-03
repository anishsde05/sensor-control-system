"""
app/main.py  —  FastAPI application factory with WebSocket live feed
"""
from __future__ import annotations
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import structlog

from config.settings import settings
from app.monitoring.metrics import configure_logging, AlertDispatcher
from app.services.state_manager import SensorStateManager
from app.services.decision_engine import DecisionEngine
from app.rules.engine import RulesEngine
from app.actuator.controller import WindowActuator
from app.api.routes import router
from app.models.sensor import ControlDecision

log = structlog.get_logger(__name__)

# WebSocket connections for live dashboard feed
_ws_clients: Set[WebSocket] = set()


async def broadcast_to_ws(data: dict):
    """Push JSON to all connected WebSocket clients."""
    if not _ws_clients:
        return
    msg = json.dumps(data, default=str)
    dead = set()
    for ws in _ws_clients.copy():
        try:
            await ws.send_text(msg)
        except Exception:
            dead.add(ws)
    _ws_clients.difference_update(dead)


# ═══════════════════════════════════════════════════════════════
#  Lifespan (startup / shutdown)
# ═══════════════════════════════════════════════════════════════

@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(settings.LOG_LEVEL)
    log.info("starting_sensor_control_system", version=settings.APP_VERSION)

    # Build services
    state_manager     = SensorStateManager()
    rules_engine      = RulesEngine()
    decision_engine   = DecisionEngine(state_manager, rules_engine)
    actuator          = WindowActuator()
    alert_dispatcher  = AlertDispatcher(settings.ALERT_WEBHOOK)

    # Wire up callbacks
    async def on_decision(decision: ControlDecision):
        # Dispatch to actuator
        ack = await actuator.dispatch(decision)
        decision_engine.update_window_state(ack.state)

        # Alert on fault
        if ack.error:
            await alert_dispatcher.actuator_fault(ack.command_id, ack.error)

        # Metrics
        from app.monitoring.metrics import (
            control_decisions_total, actuator_commands_total,
            decision_confidence_gauge, record_window_state
        )
        control_decisions_total.labels(
            flag=decision.flag, reason=decision.primary_reason
        ).inc()
        actuator_commands_total.labels(
            action=decision.flag, result=ack.state
        ).inc()
        decision_confidence_gauge.set(decision.confidence)
        record_window_state(ack.state)

        # Push to WebSocket clients
        await broadcast_to_ws({
            "event": "decision",
            "timestamp": datetime.utcnow().isoformat(),
            "flag": decision.flag,
            "reason": decision.primary_reason,
            "confidence": decision.confidence,
            "window_state": ack.state,
        })

    decision_engine.register_decision_callback(on_decision)
    actuator.register_state_callback(decision_engine.update_window_state)

    # Store in app state
    app.state.state_manager    = state_manager
    app.state.rules_engine     = rules_engine
    app.state.decision_engine  = decision_engine
    app.state.actuator         = actuator
    app.state.alert_dispatcher = alert_dispatcher

    # Seed initial simulated sensor data
    await state_manager.inject_simulated_readings()

    # Start the decision loop
    await decision_engine.start()

    # Background: refresh simulated sensors every 10s
    async def refresh_sim():
        while True:
            await asyncio.sleep(10)
            await state_manager.inject_simulated_readings()

    sim_task = asyncio.create_task(refresh_sim())

    log.info("sensor_control_system_ready")

    yield  # ← application runs here

    # Shutdown
    sim_task.cancel()
    await decision_engine.stop()
    log.info("sensor_control_system_stopped")


# ═══════════════════════════════════════════════════════════════
#  App factory
# ═══════════════════════════════════════════════════════════════

def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "Real-time sensor data processing and intelligent window control system. "
            "Ingests multi-sensor data, applies a priority-based rules engine, "
            "raises control flags (OPEN_WINDOW / CLOSE_WINDOW / NO_ACTION), "
            "and dispatches commands to the window actuator."
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Middleware: add request timing
    @app.middleware("http")
    async def add_request_id(request: Request, call_next):
        import uuid, time
        request_id = str(uuid.uuid4())[:8]
        start = time.time()
        response = await call_next(request)
        duration = round((time.time() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = str(duration)
        return response

    # Fix route dependency injection (pass request to every route)
    @app.middleware("http")
    async def inject_request(request: Request, call_next):
        request.state.app = app
        return await call_next(request)

    # Mount API routes
    app.include_router(router)

    # ── WebSocket: live decision feed ─────────────────────────────
    @app.websocket("/ws/live")
    async def websocket_live(ws: WebSocket):
        await ws.accept()
        _ws_clients.add(ws)
        log.info("ws_client_connected", total=len(_ws_clients))
        try:
            # Send current snapshot immediately
            snap = await app.state.state_manager.snapshot()
            await ws.send_text(json.dumps({
                "event": "connected",
                "timestamp": datetime.utcnow().isoformat(),
                "window_state": app.state.decision_engine.window_state,
                "snapshot": snap.model_dump(mode="json"),
            }, default=str))

            while True:
                # Keep alive — listen for client pings
                data = await ws.receive_text()
                if data == "ping":
                    await ws.send_text(json.dumps({"event": "pong"}))
        except WebSocketDisconnect:
            _ws_clients.discard(ws)
            log.info("ws_client_disconnected", total=len(_ws_clients))

    # ── Exception handlers ────────────────────────────────────────
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        log.error("unhandled_exception", error=str(exc), path=request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "type": type(exc).__name__},
        )

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.API_PORT,
        reload=settings.DEBUG,
        log_level=settings.LOG_LEVEL.lower(),
    )
