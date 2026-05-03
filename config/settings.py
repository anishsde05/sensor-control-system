"""
Central application settings with sensible defaults.
"""
from typing import Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True)

    # Application
    APP_NAME: str = "Sensor Window Control System"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = True
    LOG_LEVEL: str = "INFO"

    # API
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    API_PREFIX: str = "/api/v1"
    API_KEY: str = "dev-api-key"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    SENSOR_STREAM_KEY: str = "sensor:readings"
    CONTROL_CHANNEL: str = "window:control"
    CONSUMER_GROUP: str = "sensor-processors"

    # MQTT
    MQTT_BROKER: str = "localhost"
    MQTT_PORT: int = 1883
    MQTT_TOPIC_COMMAND: str = "window/command"
    MQTT_TOPIC_STATUS: str = "window/status"
    MQTT_TOPIC_ACK: str = "window/ack"
    MQTT_USERNAME: Optional[str] = None
    MQTT_PASSWORD: Optional[str] = None

    # InfluxDB
    INFLUX_URL: str = "http://localhost:8086"
    INFLUX_TOKEN: str = "dev-token"
    INFLUX_ORG: str = "sensor-org"
    INFLUX_BUCKET: str = "sensor-data"

    # Thresholds
    TEMP_INDOOR_HIGH: float = 28.0
    TEMP_INDOOR_LOW: float = 16.0
    TEMP_OUTDOOR_MAX: float = 40.0
    HUMIDITY_HIGH: float = 80.0
    HUMIDITY_LOW: float = 30.0
    WIND_SPEED_MAX: float = 40.0
    WIND_SPEED_WARNING: float = 25.0
    RAIN_THRESHOLD: float = 0.1
    AQI_OUTDOOR_MAX: int = 100
    CO2_INDOOR_HIGH: float = 1000.0
    CO2_INDOOR_CRITICAL: float = 1500.0

    # Processing
    DECISION_INTERVAL_SEC: float = 5.0
    SENSOR_TIMEOUT_SEC: float = 60.0
    MAX_RETRY_ACTUATOR: int = 3
    RETRY_BACKOFF_SEC: float = 2.0

    # Monitoring
    PROMETHEUS_PORT: int = 9090
    ALERT_WEBHOOK: Optional[str] = None

    @field_validator("DEBUG", mode="before")
    @classmethod
    def parse_debug(cls, value):
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"release", "prod", "production"}:
                return False
        return value

settings = Settings()
