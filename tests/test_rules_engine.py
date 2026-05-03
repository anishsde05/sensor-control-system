"""
tests/test_rules_engine.py  —  Unit tests for the rules engine
"""
import pytest
import asyncio
from datetime import datetime

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.models.sensor import (
    SensorSnapshot, ControlFlag, SensorStatus, SensorType
)
from app.rules.engine import RulesEngine


def make_snapshot(**overrides) -> SensorSnapshot:
    """Create a healthy baseline snapshot with all sensors present."""
    defaults = dict(
        temperature_indoor   = 22.0,
        temperature_outdoor  = 18.0,
        humidity_indoor      = 55.0,
        humidity_outdoor     = 60.0,
        rain_mm_per_hour     = 0.0,
        wind_speed_kmh       = 10.0,
        aqi_outdoor          = 50.0,
        co2_indoor_ppm       = 600.0,
        voc_indoor_ppb       = 100.0,
        sensor_statuses      = {
            t.value: SensorStatus.HEALTHY for t in SensorType
        },
    )
    defaults.update(overrides)
    return SensorSnapshot(**defaults)


@pytest.fixture
def engine():
    return RulesEngine()


class TestSafetyRules:
    def test_rain_triggers_close(self, engine):
        snap = make_snapshot(rain_mm_per_hour=2.5)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW
        assert "Rain" in d.primary_reason.value

    def test_high_wind_triggers_close(self, engine):
        snap = make_snapshot(wind_speed_kmh=50.0)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW
        assert "Wind" in d.primary_reason.value

    def test_rain_beats_high_co2_critical(self, engine):
        """Rain safety rule (priority 0) beats CO2 emergency (priority 2)."""
        snap = make_snapshot(rain_mm_per_hour=1.0, co2_indoor_ppm=1600.0)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW

    def test_wind_beats_high_indoor_temp(self, engine):
        """Wind safety beats comfort open."""
        snap = make_snapshot(
            wind_speed_kmh=45.0,
            temperature_indoor=35.0,
            temperature_outdoor=20.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW


class TestComfortRules:
    def test_no_action_baseline(self, engine):
        """Comfortable baseline → no action needed."""
        snap = make_snapshot()
        d = engine.evaluate(snap)
        # Either NO_ACTION or OPEN (optimal conditions) — window comfort
        assert d.flag in (ControlFlag.NO_ACTION, ControlFlag.OPEN_WINDOW)

    def test_high_indoor_temp_opens(self, engine):
        """Hot indoors + good outside → open."""
        snap = make_snapshot(
            temperature_indoor=30.0,
            temperature_outdoor=22.0,
            rain_mm_per_hour=0.0,
            wind_speed_kmh=10.0,
            aqi_outdoor=40.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.OPEN_WINDOW

    def test_poor_aqi_prevents_open(self, engine):
        """High AQI blocks opening even when indoor is hot."""
        snap = make_snapshot(
            temperature_indoor=32.0,
            temperature_outdoor=20.0,
            aqi_outdoor=150.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW

    def test_low_indoor_temp_closes(self, engine):
        snap = make_snapshot(temperature_indoor=14.0)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW

    def test_high_humidity_closes(self, engine):
        snap = make_snapshot(humidity_indoor=85.0)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW


class TestCO2Rules:
    def test_elevated_co2_opens(self, engine):
        """CO2 >= 1000 with good outdoor conditions → open."""
        snap = make_snapshot(
            co2_indoor_ppm=1100.0,
            rain_mm_per_hour=0.0,
            aqi_outdoor=60.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.OPEN_WINDOW

    def test_critical_co2_emergency_open(self, engine):
        """CO2 >= 1500 → emergency open (unless rain/wind blocks it)."""
        snap = make_snapshot(
            co2_indoor_ppm=1600.0,
            rain_mm_per_hour=0.0,
            wind_speed_kmh=5.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.OPEN_WINDOW

    def test_critical_co2_blocked_by_wind(self, engine):
        """CO2 emergency can't override wind safety."""
        snap = make_snapshot(
            co2_indoor_ppm=1600.0,
            wind_speed_kmh=50.0,
        )
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW


class TestManualOverride:
    def test_manual_override_wins(self, engine):
        engine.set_manual_override(ControlFlag.OPEN_WINDOW, "admin", "test")
        snap = make_snapshot(rain_mm_per_hour=5.0)  # rain would normally close
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.OPEN_WINDOW
        assert d.is_manual_override

    def test_clear_override_resumes_rules(self, engine):
        engine.set_manual_override(ControlFlag.OPEN_WINDOW, "admin", "test")
        engine.clear_manual_override()
        snap = make_snapshot(rain_mm_per_hour=5.0)
        d = engine.evaluate(snap)
        assert d.flag == ControlFlag.CLOSE_WINDOW
        assert not d.is_manual_override


class TestConfidenceAndAudit:
    def test_full_sensors_high_confidence(self, engine):
        snap = make_snapshot(temperature_indoor=30.0, temperature_outdoor=20.0)
        d = engine.evaluate(snap)
        assert d.confidence >= 0.8

    def test_partial_sensors_lower_confidence(self, engine):
        snap = make_snapshot(
            temperature_indoor=30.0,
            temperature_outdoor=None,
            humidity_indoor=None,
            aqi_outdoor=None,
        )
        d = engine.evaluate(snap)
        if d.confidence is not None:
            assert d.confidence <= 0.95

    def test_decision_has_triggered_rules(self, engine):
        snap = make_snapshot(rain_mm_per_hour=1.0)
        d = engine.evaluate(snap)
        assert len(d.triggered_rules) >= 1


class TestStateManager:
    @pytest.mark.asyncio
    async def test_ingest_and_snapshot(self):
        from app.services.state_manager import SensorStateManager
        from app.models.sensor import SensorReading, SensorType, SensorUnit
        sm = SensorStateManager()
        reading = SensorReading(
            sensor_id="test-01",
            sensor_type=SensorType.TEMPERATURE_INDOOR,
            value=25.5,
            unit=SensorUnit.CELSIUS,
        )
        await sm.ingest(reading)
        snap = await sm.snapshot()
        assert snap.temperature_indoor == 25.5

    @pytest.mark.asyncio
    async def test_simulated_readings(self):
        from app.services.state_manager import SensorStateManager
        sm = SensorStateManager()
        await sm.inject_simulated_readings()
        snap = await sm.snapshot()
        assert snap.temperature_indoor is not None
        assert snap.wind_speed_kmh is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
