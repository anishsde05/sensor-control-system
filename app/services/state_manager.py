"""
app/services/state_manager.py  —  In-memory sensor state with staleness tracking
"""
from __future__ import annotations
import asyncio
from datetime import datetime, timedelta
from typing import Dict, Optional
import structlog

from app.models.sensor import (
    SensorReading, SensorSnapshot, SensorType, SensorStatus, SensorUnit
)
from config.settings import settings

log = structlog.get_logger(__name__)


class SensorStateManager:
    """
    Maintains the latest reading for every sensor type.
    Marks sensors as stale when their reading is older than SENSOR_TIMEOUT_SEC.
    Exposes a fused SensorSnapshot for the rules engine.
    """

    def __init__(self):
        self._readings: Dict[str, SensorReading] = {}  # keyed by sensor_type
        self._lock = asyncio.Lock()

    async def ingest(self, reading: SensorReading) -> None:
        """Update state with a new reading."""
        async with self._lock:
            key = reading.sensor_type.value
            prev = self._readings.get(key)
            self._readings[key] = reading
            if prev and abs(reading.value - prev.value) > 5:
                log.warning(
                    "sensor_large_jump",
                    sensor_type=key,
                    prev=prev.value,
                    new=reading.value,
                )
            log.debug("sensor_ingested", sensor_type=key, value=reading.value)

    async def snapshot(self) -> SensorSnapshot:
        """Produce a fused snapshot of all sensor values with staleness flags."""
        async with self._lock:
            now = datetime.utcnow()
            timeout = timedelta(seconds=settings.SENSOR_TIMEOUT_SEC)
            statuses: Dict[str, SensorStatus] = {}

            def get_value(stype: SensorType) -> Optional[float]:
                r = self._readings.get(stype.value)
                if r is None:
                    statuses[stype.value] = SensorStatus.MISSING
                    return None
                age = now - r.timestamp
                if age > timeout:
                    statuses[stype.value] = SensorStatus.STALE
                    log.warning("sensor_stale", sensor_type=stype.value, age_sec=age.seconds)
                    return None
                statuses[stype.value] = SensorStatus.HEALTHY
                return r.value

            return SensorSnapshot(
                temperature_indoor   = get_value(SensorType.TEMPERATURE_INDOOR),
                temperature_outdoor  = get_value(SensorType.TEMPERATURE_OUTDOOR),
                humidity_indoor      = get_value(SensorType.HUMIDITY_INDOOR),
                humidity_outdoor     = get_value(SensorType.HUMIDITY_OUTDOOR),
                rain_mm_per_hour     = get_value(SensorType.RAIN),
                wind_speed_kmh       = get_value(SensorType.WIND_SPEED),
                aqi_outdoor          = get_value(SensorType.AIR_QUALITY_OUTDOOR),
                co2_indoor_ppm       = get_value(SensorType.CO2_INDOOR),
                voc_indoor_ppb       = get_value(SensorType.VOC_INDOOR),
                sensor_statuses      = statuses,
            )

    async def health(self) -> Dict[str, SensorStatus]:
        snap = await self.snapshot()
        return snap.sensor_statuses

    async def inject_simulated_readings(self) -> None:
        """Inject synthetic sensor data for demo / development mode."""
        import random, math
        t = datetime.utcnow()
        hour = t.hour
        # Simulate diurnal temperature cycle
        base_outdoor = 25 + 8 * math.sin((hour - 6) * math.pi / 12)
        base_indoor  = base_outdoor * 0.85 + 2

        simulated = [
            (SensorType.TEMPERATURE_INDOOR,  "temp-in-01",  round(base_indoor  + random.uniform(-0.3, 0.3), 1), SensorUnit.CELSIUS),
            (SensorType.TEMPERATURE_OUTDOOR, "temp-out-01", round(base_outdoor + random.uniform(-0.5, 0.5), 1), SensorUnit.CELSIUS),
            (SensorType.HUMIDITY_INDOOR,     "hum-in-01",   round(random.uniform(40, 65), 1),  SensorUnit.PERCENT),
            (SensorType.HUMIDITY_OUTDOOR,    "hum-out-01",  round(random.uniform(50, 80), 1),  SensorUnit.PERCENT),
            (SensorType.RAIN,                "rain-01",     0.0,                                SensorUnit.MM_PER_HOUR),
            (SensorType.WIND_SPEED,          "wind-01",     round(random.uniform(5, 20), 1),   SensorUnit.KM_PER_HOUR),
            (SensorType.AIR_QUALITY_OUTDOOR, "aqi-01",      round(random.uniform(30, 80), 0),  SensorUnit.AQI),
            (SensorType.CO2_INDOOR,          "co2-01",      round(random.uniform(450, 900), 0), SensorUnit.PPM),
            (SensorType.VOC_INDOOR,          "voc-01",      round(random.uniform(50, 300), 0), SensorUnit.PPB),
        ]

        for stype, sid, val, unit in simulated:
            await self.ingest(SensorReading(
                sensor_id=sid,
                sensor_type=stype,
                value=val,
                unit=unit,
                timestamp=t,
            ))
