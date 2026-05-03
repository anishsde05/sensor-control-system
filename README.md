# Intelligent Sensor Window Control System

A real-time, event-driven backend that ingests multi-sensor data through REST/MQTT APIs,
evaluates a priority-based rules engine, raises control flags (`OPEN_WINDOW` / `CLOSE_WINDOW`
/ `NO_ACTION`), and commands a physical window actuator — with full monitoring, alerting,
and manual override support.

---

## Architecture Overview

```
Sensors (Temp · Humidity · Rain · Wind · AQI · CO₂)
    │  REST POST /api/v1/sensors/reading
    ▼
API Gateway (FastAPI + auth middleware)
    │
    ▼
Sensor State Manager  ←→  Redis Streams (buffering)
    │  fused SensorSnapshot every 5s
    ▼
Rules Engine  (priority-ordered declarative rules)
    │  ControlDecision (flag + reason + confidence)
    ▼
Decision Engine  (state machine + dedup)
    │  ActuatorCommand
    ▼
Window Actuator  (MQTT publish + ACK + retry)
    │
    ▼
Physical Window  (open / close)

Cross-cutting:
  InfluxDB  ← time-series sensor history
  Prometheus/Grafana  ← metrics + dashboards
  Structured logs (structlog)
  WebSocket /ws/live  ← real-time dashboard feed
  Alert webhook  ← Slack/PagerDuty on faults
```

---

## Quick Start

### Without Docker (development)

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Run the API (simulated sensors auto-start)
python -m app.main
# or
uvicorn app.main:app --reload --port 8000

# 3. Open interactive docs
open http://localhost:8000/docs
```

### With Docker Compose (full stack)

```bash
docker-compose up -d
# API:        http://localhost:8000
# Grafana:    http://localhost:3000  (admin/admin)
# Prometheus: http://localhost:9090
# InfluxDB:   http://localhost:8086
```

---

## API Reference

All endpoints require header: `X-API-Key: dev-api-key`

### Sensor Ingestion

```
POST /api/v1/sensors/reading       — Ingest single reading
POST /api/v1/sensors/readings/batch — Ingest batch
GET  /api/v1/sensors/snapshot      — Current fused state
GET  /api/v1/sensors/health        — Sensor health status
```

**Example sensor push:**
```bash
curl -X POST http://localhost:8000/api/v1/sensors/reading \
  -H "X-API-Key: dev-api-key" \
  -H "Content-Type: application/json" \
  -d '{
    "sensor_id": "temp-indoor-01",
    "sensor_type": "temperature_indoor",
    "value": 31.5,
    "unit": "°C"
  }'
```

### Control & Decisions

```
GET  /api/v1/decisions/latest      — Last decision
POST /api/v1/decisions/trigger     — Immediate evaluation
GET  /api/v1/window/state          — Current window state
POST /api/v1/window/override       — Manual override
DELETE /api/v1/window/override     — Clear override
GET  /api/v1/window/commands/history
```

**Example manual override:**
```bash
curl -X POST http://localhost:8000/api/v1/window/override \
  -H "X-API-Key: dev-api-key" \
  -H "Content-Type: application/json" \
  -d '{
    "action": "CLOSE_WINDOW",
    "operator": "john.doe",
    "reason": "Maintenance in progress"
  }'
```

### System

```
GET /api/v1/health      — Liveness (no auth)
GET /api/v1/status      — Full system status
GET /api/v1/metrics     — Prometheus scrape
GET /api/v1/rules       — All rules + priorities
GET /api/v1/alerts/history
```

### WebSocket Live Feed

```
ws://localhost:8000/ws/live
```

Receives JSON events: `connected`, `decision`, `pong`

---

## Rules Engine

Rules are evaluated every 5 seconds (configurable). Lower priority number = higher precedence.

| Priority | Rule ID | Trigger | Action |
|---|---|---|---|
| 0 | R-000 | Wind ≥ 40 km/h | CLOSE |
| 0 | R-001 | Rain > 0.1 mm/h | CLOSE |
| 1 | R-010 | Safety sensor missing | CLOSE (fail-safe) |
| 2 | R-020 | CO₂ ≥ 1500 ppm + no rain/wind | OPEN (emergency) |
| 3 | R-030 | AQI outdoor > 100 | CLOSE |
| 3 | R-031 | Indoor humidity ≥ 80% | CLOSE |
| 3 | R-032 | Outdoor temp ≥ 40°C | CLOSE |
| 4 | R-040 | Indoor temp ≥ 28°C + outside cooler | OPEN |
| 4 | R-041 | CO₂ ≥ 1000 ppm + outside ok | OPEN |
| 4 | R-042 | All conditions optimal | OPEN |
| 5 | R-050 | Indoor temp < 16°C | CLOSE |

**Conflict resolution:** When OPEN and CLOSE rules trigger at the same priority tier, CLOSE wins (fail-safe policy). Manual overrides always win over all rules.

---

## Sensor Types

| Sensor Type | Unit | Threshold |
|---|---|---|
| `temperature_indoor` | °C | Open >28, Close <16 |
| `temperature_outdoor` | °C | Close if outdoor ≥40 |
| `humidity_indoor` | % | Close if ≥80 |
| `rain` | mm/h | Close if >0.1 |
| `wind_speed` | km/h | Close if ≥40 |
| `air_quality_outdoor` | AQI | Close if >100 |
| `co2_indoor` | ppm | Open if ≥1000, Emergency if ≥1500 |
| `voc_indoor` | ppb | Monitored |

---

## Configuration

All thresholds and settings are overridable via environment variables:

```env
TEMP_INDOOR_HIGH=28.0
WIND_SPEED_MAX=40.0
CO2_INDOOR_CRITICAL=1500.0
DECISION_INTERVAL_SEC=5.0
SENSOR_TIMEOUT_SEC=60.0
MQTT_BROKER=localhost
INFLUX_URL=http://localhost:8086
ALERT_WEBHOOK=https://hooks.slack.com/...
```

---

## Scalability & Reliability

- **Horizontal scaling:** Multiple API instances behind a load balancer share Redis state
- **Sensor staleness detection:** Sensors not updated within 60s are marked STALE and excluded
- **Fail-safe behavior:** Missing safety-critical sensors trigger `CLOSE_WINDOW`
- **Actuator retry:** Up to 3 attempts with exponential back-off; FAULT state on exhaustion
- **Command dedup:** Commands are only sent when the window state would actually change
- **Manual override:** API + TTL-based auto-expiry (optional)
- **Audit trail:** Every decision recorded with full triggered/suppressed rule list
- **Metrics:** Prometheus + Grafana with per-rule trigger counts, latencies, and window state

---

## Running Tests

```bash
pip install pytest pytest-asyncio
pytest tests/ -v
```

19 tests covering: safety rules, comfort rules, CO₂ rules, manual override, confidence scoring,
conflict resolution, state manager ingestion, and simulated sensor generation.

---

## Project Structure

```
sensor-control-system/
├── app/
│   ├── main.py              # FastAPI app factory + WebSocket
│   ├── api/routes.py        # All REST endpoints
│   ├── models/sensor.py     # Pydantic models (readings, decisions, flags)
│   ├── rules/engine.py      # Priority-based rules engine
│   ├── services/
│   │   ├── state_manager.py # Sensor state fusion + staleness
│   │   └── decision_engine.py # Evaluation loop + state machine
│   ├── actuator/controller.py # MQTT dispatch + retry + ACK
│   └── monitoring/metrics.py  # Prometheus metrics + alerts
├── config/settings.py       # Pydantic settings (env-overridable)
├── tests/test_rules_engine.py
├── docker-compose.yml
├── Dockerfile
└── requirements.txt
```
