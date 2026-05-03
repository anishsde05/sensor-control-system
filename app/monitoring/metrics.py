"""
app/monitoring/metrics.py  —  Structured logging + Prometheus metrics
"""
from __future__ import annotations
import asyncio
import time
from typing import Optional, Dict, Any
import structlog
from prometheus_client import (
    Counter, Gauge, Histogram, generate_latest, CONTENT_TYPE_LATEST
)

from app.models.sensor import ControlFlag, WindowState, SensorStatus


# ═══════════════════════════════════════════════════════════════
#  Prometheus metrics
# ═══════════════════════════════════════════════════════════════

# Counters
sensor_readings_total = Counter(
    "sensor_readings_total",
    "Total sensor readings ingested",
    ["sensor_type", "sensor_id"],
)
control_decisions_total = Counter(
    "control_decisions_total",
    "Total control decisions made",
    ["flag", "reason"],
)
actuator_commands_total = Counter(
    "actuator_commands_total",
    "Total actuator commands dispatched",
    ["action", "result"],
)
rule_triggers_total = Counter(
    "rule_triggers_total",
    "Total times each rule triggered",
    ["rule_id", "rule_name"],
)

# Gauges
window_state_gauge = Gauge(
    "window_state",
    "Current window state (1=OPEN, 0=CLOSED, -1=UNKNOWN/-1=FAULT)",
)
sensor_value_gauge = Gauge(
    "sensor_value",
    "Latest sensor reading",
    ["sensor_type", "unit"],
)
sensor_age_seconds = Gauge(
    "sensor_age_seconds",
    "Age of latest sensor reading in seconds",
    ["sensor_type"],
)
decision_confidence_gauge = Gauge(
    "decision_confidence",
    "Confidence of the last control decision",
)
active_manual_override = Gauge(
    "active_manual_override",
    "1 if manual override is active, 0 otherwise",
)

# Histograms
decision_latency = Histogram(
    "decision_latency_seconds",
    "Time from snapshot to decision",
    buckets=[0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0],
)
actuator_latency = Histogram(
    "actuator_latency_seconds",
    "Time from command dispatch to ACK",
    buckets=[0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0],
)


# ═══════════════════════════════════════════════════════════════
#  Structured logger setup
# ═══════════════════════════════════════════════════════════════

def configure_logging(level: str = "INFO"):
    import logging
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(colors=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
    )


# ═══════════════════════════════════════════════════════════════
#  Alert dispatcher
# ═══════════════════════════════════════════════════════════════

log = structlog.get_logger(__name__)


class AlertDispatcher:
    """Sends webhook alerts for critical events."""

    def __init__(self, webhook_url: Optional[str] = None):
        self.webhook_url = webhook_url
        self._alert_history: list = []

    async def send(self, level: str, title: str, body: str, context: Dict[str, Any] = {}):
        alert = {
            "level": level,
            "title": title,
            "body": body,
            "context": context,
            "timestamp": time.time(),
        }
        self._alert_history.append(alert)
        log.warning("alert_dispatched", level=level, title=title)

        if self.webhook_url:
            import httpx
            payload = {
                "text": f"*[{level.upper()}]* {title}\n{body}",
                "attachments": [{"fields": [
                    {"title": k, "value": str(v), "short": True}
                    for k, v in context.items()
                ]}],
            }
            try:
                async with httpx.AsyncClient() as client:
                    await client.post(self.webhook_url, json=payload, timeout=5.0)
            except Exception as exc:
                log.error("alert_webhook_failed", error=str(exc))

    async def sensor_fault(self, sensor_type: str):
        await self.send(
            "critical",
            f"Sensor fault: {sensor_type}",
            "Safety-critical sensor is not responding. System in fail-safe mode.",
            {"sensor_type": sensor_type},
        )

    async def actuator_fault(self, command_id: str, error: str):
        await self.send(
            "critical",
            "Window actuator failure",
            f"Failed to execute window command after retries: {error}",
            {"command_id": command_id, "error": error},
        )

    async def co2_critical(self, value: float):
        await self.send(
            "warning",
            "CO₂ critical level",
            f"Indoor CO₂ reached {value} ppm. Emergency ventilation triggered.",
            {"co2_ppm": value},
        )

    @property
    def alert_history(self) -> list:
        return self._alert_history[-100:]


# ═══════════════════════════════════════════════════════════════
#  Metrics helpers
# ═══════════════════════════════════════════════════════════════

def record_window_state(state: WindowState):
    state_map = {
        WindowState.OPEN:    1,
        WindowState.CLOSED:  0,
        WindowState.MOVING: -1,
        WindowState.UNKNOWN: -1,
        WindowState.FAULT:  -2,
    }
    window_state_gauge.set(state_map.get(state, -1))


def get_metrics_text() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
