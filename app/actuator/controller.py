"""
app/actuator/controller.py  —  Window actuator interface (MQTT + retry + ack)
"""
from __future__ import annotations
import asyncio
import json
from datetime import datetime
from typing import Optional, Dict
import structlog
from tenacity import (
    retry, stop_after_attempt, wait_exponential,
    retry_if_exception_type, before_sleep_log
)
import logging

from app.models.sensor import (
    ControlDecision, ControlFlag, ActuatorCommand, ActuatorAck, WindowState
)
from config.settings import settings

log = structlog.get_logger(__name__)
_tenacity_log = logging.getLogger("tenacity")


class WindowActuator:
    """
    Sends commands to the physical window actuator via MQTT.
    Falls back to simulated mode when broker is unavailable.

    Command flow:
        ControlDecision
            → ActuatorCommand (serialised)
            → MQTT publish to window/command
            → await ACK on window/ack (with timeout)
            → update DecisionEngine window state

    Retry policy:
        Up to MAX_RETRY_ACTUATOR attempts with exponential back-off.
        On exhausted retries: log critical alert, emit FAULT state.
    """

    def __init__(self):
        self._mqtt_client = None
        self._pending_acks: Dict[str, asyncio.Future] = {}
        self._simulated_state: WindowState = WindowState.CLOSED
        self._simulated_mode: bool = True  # flip to False with real MQTT broker
        self._command_history: list = []
        self._on_state_update = None

    def register_state_callback(self, callback):
        self._on_state_update = callback

    # ── Public dispatch ───────────────────────────────────────────

    async def dispatch(self, decision: ControlDecision) -> ActuatorAck:
        """Translate decision → command → send with retry."""
        command = ActuatorCommand(
            action=decision.flag,
            decision_id=decision.decision_id,
            priority=0 if decision.primary_reason.value.startswith("Indoor CO₂") else 1,
        )

        log.info(
            "actuator_dispatch",
            command_id=command.command_id,
            action=command.action,
            priority=command.priority,
        )

        try:
            ack = await self._send_with_retry(command)
        except Exception as exc:
            log.critical("actuator_exhausted_retries", error=str(exc), command_id=command.command_id)
            ack = ActuatorAck(
                command_id=command.command_id,
                device_id="window-actuator-01",
                state=WindowState.FAULT,
                error=str(exc),
            )

        self._command_history.append({
            "command_id": command.command_id,
            "action": command.action,
            "sent_at": command.timestamp.isoformat(),
            "ack_state": ack.state,
            "error": ack.error,
        })

        if self._on_state_update:
            self._on_state_update(ack.state)

        return ack

    # ── MQTT or simulated send ────────────────────────────────────

    @retry(
        stop=stop_after_attempt(settings.MAX_RETRY_ACTUATOR),
        wait=wait_exponential(multiplier=settings.RETRY_BACKOFF_SEC, min=1, max=10),
        retry=retry_if_exception_type(TimeoutError),
        before_sleep=before_sleep_log(_tenacity_log, logging.WARNING),
        reraise=True,
    )
    async def _send_with_retry(self, command: ActuatorCommand) -> ActuatorAck:
        if self._simulated_mode:
            return await self._simulate_actuator(command)
        return await self._publish_mqtt(command)

    async def _simulate_actuator(self, command: ActuatorCommand) -> ActuatorAck:
        """
        Simulates a physical actuator: random ~150ms latency, 3% failure rate.
        """
        import random
        await asyncio.sleep(random.uniform(0.1, 0.25))  # physical travel time

        # Simulate occasional hardware fault (3%)
        if random.random() < 0.03:
            raise TimeoutError("Simulated actuator timeout")

        # Update simulated state
        if command.action == ControlFlag.OPEN_WINDOW:
            self._simulated_state = WindowState.OPEN
        elif command.action == ControlFlag.CLOSE_WINDOW:
            self._simulated_state = WindowState.CLOSED

        ack = ActuatorAck(
            command_id=command.command_id,
            device_id="sim-window-actuator-01",
            state=self._simulated_state,
        )
        log.info(
            "actuator_ack_received",
            command_id=command.command_id,
            state=ack.state,
            mode="simulated",
        )
        return ack

    async def _publish_mqtt(self, command: ActuatorCommand) -> ActuatorAck:
        """Real MQTT publish + wait for ACK. Requires broker."""
        payload = json.dumps({
            "command_id": command.command_id,
            "action": command.action.value,
            "timestamp": command.timestamp.isoformat(),
            "ttl": command.ttl_seconds,
        })

        # Publish
        if self._mqtt_client:
            await self._mqtt_client.publish(settings.MQTT_TOPIC_COMMAND, payload, qos=1)

        # Await ACK with timeout
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending_acks[command.command_id] = future
        try:
            ack = await asyncio.wait_for(future, timeout=command.ttl_seconds)
        except asyncio.TimeoutError:
            del self._pending_acks[command.command_id]
            raise TimeoutError(f"Actuator ACK timeout for {command.command_id}")
        return ack

    def handle_ack_message(self, payload: dict):
        """Called when MQTT message arrives on window/ack topic."""
        cmd_id = payload.get("command_id")
        if cmd_id and cmd_id in self._pending_acks:
            ack = ActuatorAck(
                command_id=cmd_id,
                device_id=payload.get("device_id", "unknown"),
                state=WindowState(payload.get("state", "UNKNOWN")),
                error=payload.get("error"),
            )
            future = self._pending_acks.pop(cmd_id)
            if not future.done():
                future.set_result(ack)

    # ── Status ────────────────────────────────────────────────────

    @property
    def current_state(self) -> WindowState:
        return self._simulated_state

    @property
    def command_history(self) -> list:
        return self._command_history[-50:]  # last 50 commands

    async def connect_mqtt(self):
        """Connect to real MQTT broker if configured."""
        try:
            import asyncio_mqtt as mqtt
            self._mqtt_client = mqtt.Client(
                hostname=settings.MQTT_BROKER,
                port=settings.MQTT_PORT,
                username=settings.MQTT_USERNAME,
                password=settings.MQTT_PASSWORD,
            )
            await self._mqtt_client.__aenter__()
            self._simulated_mode = False
            log.info("mqtt_connected", broker=settings.MQTT_BROKER)
        except Exception as exc:
            log.warning("mqtt_unavailable_using_simulation", error=str(exc))
            self._simulated_mode = True
