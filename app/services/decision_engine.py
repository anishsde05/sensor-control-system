"""
app/services/decision_engine.py  —  Periodic evaluation loop + state machine
"""
from __future__ import annotations
import asyncio
from datetime import datetime
from typing import Optional, Callable, Awaitable
import structlog

from app.models.sensor import (
    ControlDecision, ControlFlag, WindowState, SensorSnapshot, ManualOverrideRequest
)
from app.rules.engine import RulesEngine
from app.services.state_manager import SensorStateManager
from config.settings import settings

log = structlog.get_logger(__name__)


class DecisionEngine:
    """
    Runs the evaluation loop every DECISION_INTERVAL_SEC seconds.
    Emits control decisions and dispatches them via a registered callback.
    Maintains the current window state machine.
    """

    def __init__(
        self,
        state_manager: SensorStateManager,
        rules_engine: RulesEngine,
    ):
        self.state_manager = state_manager
        self.rules_engine = rules_engine
        self._window_state: WindowState = WindowState.UNKNOWN
        self._last_decision: Optional[ControlDecision] = None
        self._last_snapshot: Optional[SensorSnapshot] = None
        self._total_decisions: int = 0
        self._total_commands: int = 0
        self._started_at: datetime = datetime.utcnow()
        self._running = False
        self._task: Optional[asyncio.Task] = None

        # Registered callback — actuator service registers here
        self._on_decision: Optional[Callable[[ControlDecision], Awaitable[None]]] = None

    # ── Lifecycle ─────────────────────────────────────────────────

    def register_decision_callback(
        self, callback: Callable[[ControlDecision], Awaitable[None]]
    ):
        self._on_decision = callback

    async def start(self):
        self._running = True
        self._task = asyncio.create_task(self._evaluation_loop())
        log.info("decision_engine_started", interval=settings.DECISION_INTERVAL_SEC)

    async def stop(self):
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("decision_engine_stopped")

    # ── Evaluation loop ───────────────────────────────────────────

    async def _evaluation_loop(self):
        while self._running:
            try:
                await self._evaluate_and_dispatch()
            except Exception as exc:
                log.error("evaluation_loop_error", error=str(exc))
            await asyncio.sleep(settings.DECISION_INTERVAL_SEC)

    async def _evaluate_and_dispatch(self):
        snapshot = await self.state_manager.snapshot()
        self._last_snapshot = snapshot
        decision = self.rules_engine.evaluate(snapshot)
        self._last_decision = decision
        self._total_decisions += 1

        log.info(
            "decision_produced",
            decision_id=decision.decision_id,
            flag=decision.flag,
            reason=decision.primary_reason,
            confidence=decision.confidence,
        )

        # Only send command if action differs from current state (avoid redundant commands)
        if self._should_send_command(decision):
            self._total_commands += 1
            if self._on_decision:
                await self._on_decision(decision)

    def _should_send_command(self, decision: ControlDecision) -> bool:
        """Suppress command if window is already in the desired state."""
        if decision.flag == ControlFlag.NO_ACTION:
            return False
        if decision.flag == ControlFlag.OPEN_WINDOW and self._window_state == WindowState.OPEN:
            return False
        if decision.flag == ControlFlag.CLOSE_WINDOW and self._window_state == WindowState.CLOSED:
            return False
        return True

    # ── Window state updates from actuator ────────────────────────

    def update_window_state(self, state: WindowState):
        prev = self._window_state
        self._window_state = state
        if prev != state:
            log.info("window_state_changed", prev=prev, new=state)

    # ── Manual override ───────────────────────────────────────────

    async def apply_manual_override(self, req: ManualOverrideRequest):
        self.rules_engine.set_manual_override(req.action, req.operator, req.reason)
        log.warning(
            "manual_override_applied",
            action=req.action, operator=req.operator, reason=req.reason
        )
        # Immediately re-evaluate to apply override
        await self._evaluate_and_dispatch()

    async def clear_manual_override(self):
        self.rules_engine.clear_manual_override()
        log.info("manual_override_cleared")

    # ── Status accessors ──────────────────────────────────────────

    @property
    def window_state(self) -> WindowState:
        return self._window_state

    @property
    def last_decision(self) -> Optional[ControlDecision]:
        return self._last_decision

    @property
    def last_snapshot(self) -> Optional[SensorSnapshot]:
        return self._last_snapshot

    @property
    def total_decisions(self) -> int:
        return self._total_decisions

    @property
    def total_commands(self) -> int:
        return self._total_commands

    @property
    def uptime_seconds(self) -> float:
        return (datetime.utcnow() - self._started_at).total_seconds()
