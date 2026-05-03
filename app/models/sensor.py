"""
app/models/sensor.py  —  All Pydantic models for the system
"""
from __future__ import annotations
from enum import Enum
from typing import Optional, Dict, Any, List
from pydantic import BaseModel, Field, field_validator
from datetime import datetime
import uuid


# ═══════════════════════════════════════════════════════════════
#  Enumerations
# ═══════════════════════════════════════════════════════════════

class SensorType(str, Enum):
    TEMPERATURE_INDOOR   = "temperature_indoor"
    TEMPERATURE_OUTDOOR  = "temperature_outdoor"
    HUMIDITY_INDOOR      = "humidity_indoor"
    HUMIDITY_OUTDOOR     = "humidity_outdoor"
    RAIN                 = "rain"
    WIND_SPEED           = "wind_speed"
    AIR_QUALITY_OUTDOOR  = "air_quality_outdoor"
    CO2_INDOOR           = "co2_indoor"
    VOC_INDOOR           = "voc_indoor"


class SensorUnit(str, Enum):
    CELSIUS      = "°C"
    PERCENT      = "%"
    MM_PER_HOUR  = "mm/h"
    KM_PER_HOUR  = "km/h"
    AQI          = "AQI"
    PPM          = "ppm"
    PPB          = "ppb"


class ControlFlag(str, Enum):
    OPEN_WINDOW    = "OPEN_WINDOW"
    CLOSE_WINDOW   = "CLOSE_WINDOW"
    NO_ACTION      = "NO_ACTION"


class DecisionReason(str, Enum):
    TEMP_HIGH_INDOOR        = "Indoor temperature too high"
    TEMP_LOW_INDOOR         = "Indoor temperature too low"
    RAIN_DETECTED           = "Rain detected"
    WIND_SPEED_EXCEEDED     = "Wind speed exceeded safety limit"
    HUMIDITY_HIGH           = "Humidity too high"
    AIR_QUALITY_POOR        = "Outdoor air quality poor"
    CO2_HIGH                = "Indoor CO₂ elevated"
    CO2_CRITICAL            = "Indoor CO₂ critical — emergency ventilation"
    MANUAL_OVERRIDE         = "Manual override by operator"
    SENSOR_FAILURE_SAFE     = "Sensor failure — fail-safe close"
    OUTDOOR_TOO_HOT         = "Outdoor temperature too high"
    CONDITIONS_OPTIMAL      = "Optimal ventilation conditions"
    CONFLICTING_CONDITIONS  = "Conflicting sensor conditions — default close"


class WindowState(str, Enum):
    OPEN    = "OPEN"
    CLOSED  = "CLOSED"
    MOVING  = "MOVING"
    UNKNOWN = "UNKNOWN"
    FAULT   = "FAULT"


class SensorStatus(str, Enum):
    HEALTHY  = "healthy"
    STALE    = "stale"
    MISSING  = "missing"
    ERROR    = "error"


# ═══════════════════════════════════════════════════════════════
#  Sensor Reading
# ═══════════════════════════════════════════════════════════════

class SensorReading(BaseModel):
    """Single reading from one sensor."""
    reading_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    sensor_id: str
    sensor_type: SensorType
    value: float
    unit: SensorUnit
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    location: Optional[str] = None
    quality_score: float = Field(default=1.0, ge=0.0, le=1.0)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("value")
    @classmethod
    def value_must_be_finite(cls, v: float) -> float:
        import math
        if math.isnan(v) or math.isinf(v):
            raise ValueError("Sensor value must be a finite number")
        return v

    model_config = {"json_schema_extra": {
        "example": {
            "sensor_id": "temp-indoor-01",
            "sensor_type": "temperature_indoor",
            "value": 29.5,
            "unit": "°C",
        }
    }}


class SensorReadingBatch(BaseModel):
    """Batch ingestion payload."""
    readings: List[SensorReading]
    source: str = "api"


# ═══════════════════════════════════════════════════════════════
#  Aggregated Sensor State
# ═══════════════════════════════════════════════════════════════

class SensorSnapshot(BaseModel):
    """Point-in-time fused state of all sensors for the rules engine."""
    snapshot_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=datetime.utcnow)

    temperature_indoor:   Optional[float] = None
    temperature_outdoor:  Optional[float] = None
    humidity_indoor:      Optional[float] = None
    humidity_outdoor:     Optional[float] = None
    rain_mm_per_hour:     Optional[float] = None
    wind_speed_kmh:       Optional[float] = None
    aqi_outdoor:          Optional[float] = None
    co2_indoor_ppm:       Optional[float] = None
    voc_indoor_ppb:       Optional[float] = None

    sensor_statuses: Dict[str, SensorStatus] = Field(default_factory=dict)

    @property
    def rain_detected(self) -> bool:
        return self.rain_mm_per_hour is not None and self.rain_mm_per_hour > 0.1

    @property
    def any_sensor_missing(self) -> bool:
        return any(s in (SensorStatus.MISSING, SensorStatus.ERROR)
                   for s in self.sensor_statuses.values())


# ═══════════════════════════════════════════════════════════════
#  Decision & Control
# ═══════════════════════════════════════════════════════════════

class RuleEvaluation(BaseModel):
    """Result of evaluating one rule."""
    rule_id: str
    rule_name: str
    triggered: bool
    priority: int
    flag: ControlFlag
    reason: DecisionReason
    sensor_values: Dict[str, Any] = Field(default_factory=dict)


class ControlDecision(BaseModel):
    """Final decision produced by the rules engine."""
    decision_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    flag: ControlFlag
    primary_reason: DecisionReason
    confidence: float = Field(ge=0.0, le=1.0)
    triggered_rules: List[RuleEvaluation] = Field(default_factory=list)
    suppressed_rules: List[RuleEvaluation] = Field(default_factory=list)
    snapshot_id: str = ""
    is_manual_override: bool = False
    override_by: Optional[str] = None


# ═══════════════════════════════════════════════════════════════
#  Actuator
# ═══════════════════════════════════════════════════════════════

class ActuatorCommand(BaseModel):
    """Command sent to the window actuator."""
    command_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    action: ControlFlag
    decision_id: str
    target_device: str = "window-actuator-01"
    priority: int = 1   # 1=normal, 0=emergency
    ttl_seconds: int = 30


class ActuatorAck(BaseModel):
    """Acknowledgment received from the actuator."""
    command_id: str
    device_id: str
    state: WindowState
    received_at: datetime = Field(default_factory=datetime.utcnow)
    error: Optional[str] = None


# ═══════════════════════════════════════════════════════════════
#  API response wrappers
# ═══════════════════════════════════════════════════════════════

class SystemStatus(BaseModel):
    app_version: str
    uptime_seconds: float
    window_state: WindowState
    last_decision: Optional[ControlDecision] = None
    last_snapshot: Optional[SensorSnapshot] = None
    active_rules: int
    sensor_health: Dict[str, SensorStatus]
    total_decisions: int
    total_commands_sent: int


class ManualOverrideRequest(BaseModel):
    action: ControlFlag
    operator: str
    reason: str
    duration_minutes: Optional[int] = None  # None = indefinite


class HealthResponse(BaseModel):
    status: str
    timestamp: datetime = Field(default_factory=datetime.utcnow)
    services: Dict[str, str]
