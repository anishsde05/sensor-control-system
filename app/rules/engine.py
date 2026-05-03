"""
app/rules/engine.py  —  Priority-based rules engine with conflict resolution
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Callable, Optional
import structlog

from app.models.sensor import (
    SensorSnapshot, ControlFlag, ControlDecision,
    DecisionReason, RuleEvaluation
)
from config.settings import settings

log = structlog.get_logger(__name__)


# ═══════════════════════════════════════════════════════════════
#  Rule dataclass
# ═══════════════════════════════════════════════════════════════

@dataclass
class Rule:
    """
    A single declarative rule.

    priority: lower number = higher priority (0 = safety-critical).
    condition: callable(SensorSnapshot) → bool
    flag: what action to raise when triggered
    reason: human-readable explanation
    """
    rule_id: str
    name: str
    priority: int
    flag: ControlFlag
    reason: DecisionReason
    condition: Callable[[SensorSnapshot], bool]
    enabled: bool = True
    description: str = ""


# ═══════════════════════════════════════════════════════════════
#  All rules (ordered by priority)
# ═══════════════════════════════════════════════════════════════

def build_rules(s=settings) -> List[Rule]:
    """
    Return the full ordered rule list.
    Priority 0 = safety-critical overrides.
    Priority 1 = sensor failure fail-safe.
    Priority 2 = environmental hazards.
    Priority 3 = comfort / air quality.
    Priority 4 = default state.
    """
    return [
        # ── Priority 0: Safety overrides ─────────────────────────────
        Rule(
            rule_id="R-000",
            name="wind_speed_safety",
            priority=0,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.WIND_SPEED_EXCEEDED,
            description="Immediate close when wind speed is unsafe",
            condition=lambda snap: (
                snap.wind_speed_kmh is not None and
                snap.wind_speed_kmh >= s.WIND_SPEED_MAX
            ),
        ),
        Rule(
            rule_id="R-001",
            name="rain_detected_safety",
            priority=0,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.RAIN_DETECTED,
            description="Close immediately when rain detected",
            condition=lambda snap: snap.rain_detected,
        ),

        # ── Priority 1: Sensor failure fail-safe ─────────────────────
        Rule(
            rule_id="R-010",
            name="sensor_failure_failsafe",
            priority=1,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.SENSOR_FAILURE_SAFE,
            description="Close window when safety-critical sensors fail",
            condition=lambda snap: _safety_sensor_missing(snap),
        ),

        # ── Priority 2: Air quality emergency ────────────────────────
        Rule(
            rule_id="R-020",
            name="co2_critical_emergency",
            priority=2,
            flag=ControlFlag.OPEN_WINDOW,
            reason=DecisionReason.CO2_CRITICAL,
            description="Emergency ventilation when CO₂ is critical",
            condition=lambda snap: (
                snap.co2_indoor_ppm is not None and
                snap.co2_indoor_ppm >= s.CO2_INDOOR_CRITICAL and
                not snap.rain_detected and
                (snap.wind_speed_kmh is None or snap.wind_speed_kmh < s.WIND_SPEED_MAX)
            ),
        ),

        # ── Priority 3: Environmental hazards ────────────────────────
        Rule(
            rule_id="R-030",
            name="outdoor_air_quality_poor",
            priority=3,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.AIR_QUALITY_POOR,
            description="Close when outdoor AQI is unhealthy",
            condition=lambda snap: (
                snap.aqi_outdoor is not None and
                snap.aqi_outdoor > s.AQI_OUTDOOR_MAX
            ),
        ),
        Rule(
            rule_id="R-031",
            name="humidity_too_high",
            priority=3,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.HUMIDITY_HIGH,
            description="Close when indoor humidity is too high",
            condition=lambda snap: (
                snap.humidity_indoor is not None and
                snap.humidity_indoor >= s.HUMIDITY_HIGH
            ),
        ),
        Rule(
            rule_id="R-032",
            name="outdoor_too_hot",
            priority=3,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.OUTDOOR_TOO_HOT,
            description="Close when outdoor temperature would worsen indoor heat",
            condition=lambda snap: (
                snap.temperature_outdoor is not None and
                snap.temperature_indoor is not None and
                snap.temperature_outdoor >= s.TEMP_OUTDOOR_MAX and
                snap.temperature_outdoor >= snap.temperature_indoor
            ),
        ),

        # ── Priority 4: Comfort — open conditions ────────────────────
        Rule(
            rule_id="R-040",
            name="indoor_temp_high_open",
            priority=4,
            flag=ControlFlag.OPEN_WINDOW,
            reason=DecisionReason.TEMP_HIGH_INDOOR,
            description="Open when indoor temperature is high and conditions allow",
            condition=lambda snap: _should_open_for_temp(snap, s),
        ),
        Rule(
            rule_id="R-041",
            name="co2_elevated_open",
            priority=4,
            flag=ControlFlag.OPEN_WINDOW,
            reason=DecisionReason.CO2_HIGH,
            description="Open when indoor CO₂ is elevated and outside air is acceptable",
            condition=lambda snap: (
                snap.co2_indoor_ppm is not None and
                snap.co2_indoor_ppm >= s.CO2_INDOOR_HIGH and
                not snap.rain_detected and
                (snap.aqi_outdoor is None or snap.aqi_outdoor <= s.AQI_OUTDOOR_MAX) and
                (snap.wind_speed_kmh is None or snap.wind_speed_kmh < s.WIND_SPEED_MAX)
            ),
        ),
        Rule(
            rule_id="R-042",
            name="optimal_conditions",
            priority=4,
            flag=ControlFlag.OPEN_WINDOW,
            reason=DecisionReason.CONDITIONS_OPTIMAL,
            description="Open when all conditions are optimal for natural ventilation",
            condition=lambda snap: _optimal_ventilation(snap, s),
        ),

        # ── Priority 5: Close to conserve ────────────────────────────
        Rule(
            rule_id="R-050",
            name="indoor_temp_low_close",
            priority=5,
            flag=ControlFlag.CLOSE_WINDOW,
            reason=DecisionReason.TEMP_LOW_INDOOR,
            description="Close when indoor temperature falls below comfort zone",
            condition=lambda snap: (
                snap.temperature_indoor is not None and
                snap.temperature_indoor < s.TEMP_INDOOR_LOW
            ),
        ),
    ]


# ═══════════════════════════════════════════════════════════════
#  Helper predicates
# ═══════════════════════════════════════════════════════════════

def _safety_sensor_missing(snap: SensorSnapshot) -> bool:
    """Wind and rain sensors are safety-critical; others degrade gracefully."""
    from app.models.sensor import SensorType, SensorStatus
    critical = [SensorType.RAIN, SensorType.WIND_SPEED]
    for stype in critical:
        status = snap.sensor_statuses.get(stype.value)
        if status in (SensorStatus.ERROR, SensorStatus.MISSING):
            return True
    return False


def _should_open_for_temp(snap: SensorSnapshot, s) -> bool:
    """Open if indoor is hot, outdoor is cooler, no rain/wind/AQI issues."""
    if snap.temperature_indoor is None:
        return False
    if snap.temperature_indoor < s.TEMP_INDOOR_HIGH:
        return False
    if snap.rain_detected:
        return False
    if snap.wind_speed_kmh is not None and snap.wind_speed_kmh >= s.WIND_SPEED_MAX:
        return False
    if snap.aqi_outdoor is not None and snap.aqi_outdoor > s.AQI_OUTDOOR_MAX:
        return False
    # Only open if outdoor is meaningfully cooler
    if (snap.temperature_outdoor is not None and
            snap.temperature_outdoor >= snap.temperature_indoor - 1.0):
        return False
    return True


def _optimal_ventilation(snap: SensorSnapshot, s) -> bool:
    """All sensors present and all within comfortable ranges for open."""
    if any(v is None for v in [
        snap.temperature_indoor, snap.temperature_outdoor,
        snap.humidity_indoor, snap.rain_mm_per_hour, snap.wind_speed_kmh
    ]):
        return False
    return (
        s.TEMP_INDOOR_LOW <= snap.temperature_indoor <= s.TEMP_INDOOR_HIGH and
        snap.temperature_outdoor < snap.temperature_indoor and
        snap.humidity_indoor < s.HUMIDITY_HIGH and
        not snap.rain_detected and
        snap.wind_speed_kmh < s.WIND_SPEED_WARNING and
        (snap.aqi_outdoor is None or snap.aqi_outdoor <= s.AQI_OUTDOOR_MAX)
    )


# ═══════════════════════════════════════════════════════════════
#  Rules Engine
# ═══════════════════════════════════════════════════════════════

class RulesEngine:
    """
    Evaluates all rules against a SensorSnapshot and produces a ControlDecision.

    Algorithm:
    1. Evaluate every enabled rule.
    2. Sort triggered rules by priority (ascending = higher priority first).
    3. The highest-priority triggered rule determines the final flag.
    4. Detect conflicts (open vs close in same priority tier) → apply conflict policy.
    5. Manual override always wins if active.
    """

    def __init__(self):
        self.rules: List[Rule] = build_rules()
        self._manual_override: Optional[tuple[ControlFlag, str, str]] = None
        log.info("rules_engine_initialized", rule_count=len(self.rules))

    # ── Public API ────────────────────────────────────────────────

    def set_manual_override(self, flag: ControlFlag, operator: str, reason: str):
        self._manual_override = (flag, operator, reason)
        log.warning("manual_override_set", flag=flag, operator=operator)

    def clear_manual_override(self):
        self._manual_override = None
        log.info("manual_override_cleared")

    def evaluate(self, snapshot: SensorSnapshot) -> ControlDecision:
        """
        Core evaluation method. Returns a fully-reasoned ControlDecision.
        """
        # ── Manual override wins unconditionally ─────────────────
        if self._manual_override:
            flag, operator, reason_str = self._manual_override
            return ControlDecision(
                flag=flag,
                primary_reason=DecisionReason.MANUAL_OVERRIDE,
                confidence=1.0,
                snapshot_id=snapshot.snapshot_id,
                is_manual_override=True,
                override_by=operator,
            )

        # ── Evaluate all rules ────────────────────────────────────
        triggered: List[RuleEvaluation] = []
        suppressed: List[RuleEvaluation] = []

        for rule in self.rules:
            if not rule.enabled:
                continue
            try:
                fired = rule.condition(snapshot)
            except Exception as exc:
                log.error("rule_eval_error", rule_id=rule.rule_id, error=str(exc))
                fired = False

            eval_result = RuleEvaluation(
                rule_id=rule.rule_id,
                rule_name=rule.name,
                triggered=fired,
                priority=rule.priority,
                flag=rule.flag,
                reason=rule.reason,
                sensor_values=self._extract_sensor_values(snapshot, rule),
            )

            if fired:
                triggered.append(eval_result)
            else:
                suppressed.append(eval_result)

        # ── No rules triggered ────────────────────────────────────
        if not triggered:
            return ControlDecision(
                flag=ControlFlag.NO_ACTION,
                primary_reason=DecisionReason.CONDITIONS_OPTIMAL,
                confidence=0.9,
                triggered_rules=[],
                suppressed_rules=suppressed,
                snapshot_id=snapshot.snapshot_id,
            )

        # ── Sort by priority ──────────────────────────────────────
        triggered.sort(key=lambda r: r.priority)
        top_priority = triggered[0].priority
        top_tier = [r for r in triggered if r.priority == top_priority]

        # ── Conflict detection within same priority tier ──────────
        flags_in_tier = {r.flag for r in top_tier}
        if ControlFlag.OPEN_WINDOW in flags_in_tier and ControlFlag.CLOSE_WINDOW in flags_in_tier:
            # Safety policy: when in doubt, close
            log.warning(
                "rule_conflict_detected",
                priority=top_priority,
                conflicting_rules=[r.rule_id for r in top_tier],
            )
            winner = ControlFlag.CLOSE_WINDOW
            reason = DecisionReason.CONFLICTING_CONDITIONS
            confidence = 0.6
        else:
            winner_rule = top_tier[0]
            winner = winner_rule.flag
            reason = winner_rule.reason
            confidence = self._compute_confidence(triggered, snapshot)

        log.info(
            "decision_made",
            flag=winner,
            reason=reason,
            triggered_count=len(triggered),
            confidence=confidence,
        )

        return ControlDecision(
            flag=winner,
            primary_reason=reason,
            confidence=confidence,
            triggered_rules=triggered,
            suppressed_rules=suppressed,
            snapshot_id=snapshot.snapshot_id,
        )

    def get_rules_summary(self) -> List[dict]:
        return [
            {
                "rule_id": r.rule_id,
                "name": r.name,
                "priority": r.priority,
                "flag": r.flag,
                "reason": r.reason,
                "enabled": r.enabled,
                "description": r.description,
            }
            for r in self.rules
        ]

    # ── Internals ─────────────────────────────────────────────────

    @staticmethod
    def _extract_sensor_values(snap: SensorSnapshot, rule: Rule) -> dict:
        """Pull relevant sensor values for audit logging."""
        return {
            "temperature_indoor":  snap.temperature_indoor,
            "temperature_outdoor": snap.temperature_outdoor,
            "humidity_indoor":     snap.humidity_indoor,
            "rain_mm_per_hour":    snap.rain_mm_per_hour,
            "wind_speed_kmh":      snap.wind_speed_kmh,
            "aqi_outdoor":         snap.aqi_outdoor,
            "co2_indoor_ppm":      snap.co2_indoor_ppm,
        }

    @staticmethod
    def _compute_confidence(triggered: List[RuleEvaluation], snap: SensorSnapshot) -> float:
        """Confidence is lower when sensors are missing or conflicting rules exist."""
        base = 0.95
        # Penalise missing sensors
        present = sum(1 for v in [
            snap.temperature_indoor, snap.temperature_outdoor,
            snap.humidity_indoor, snap.rain_mm_per_hour,
            snap.wind_speed_kmh, snap.aqi_outdoor
        ] if v is not None)
        coverage_penalty = max(0.0, (6 - present) * 0.05)
        return round(min(1.0, base - coverage_penalty), 3)
