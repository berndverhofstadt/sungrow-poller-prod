import os
from pathlib import Path

MIN_POLL_INTERVAL_SECONDS = 10
BASE_FAILURE_THRESHOLD_FOR_BACKOFF = 3
CIRCUIT_BREAKER_FAILURE_THRESHOLD = 10
MAX_BACKOFF_INTERVAL_SECONDS = 300
COOLDOWN_SECONDS = 900
INTER_REGISTER_DELAY_SECONDS = 0.03


def env_int(name, default):
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer") from exc


def env_str(name, default):
    value = os.getenv(name)
    return default if value is None or value == "" else value


def _load_local_dotenv():
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or key in os.environ:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value


def load_config():
    _load_local_dotenv()

    host = os.getenv("SUNGROW_HOST")
    if not host:
        raise RuntimeError("SUNGROW_HOST must be set")

    mqtt_host = os.getenv("MQTT_HOST")
    if not mqtt_host:
        raise RuntimeError("MQTT_HOST must be set")

    poll_interval = max(MIN_POLL_INTERVAL_SECONDS, env_int("POLL_INTERVAL_SECONDS", 15))
    return {
        "sungrow_host": host,
        "sungrow_port": env_int("SUNGROW_PORT", 502),
        "sungrow_unit_id": env_int("SUNGROW_UNIT_ID", 1),
        "poll_interval_seconds": poll_interval,
        "register_categories": env_str("REGISTER_CATEGORIES", "all"),
        "mqtt_host": mqtt_host,
        "mqtt_port": env_int("MQTT_PORT", 1883),
        "mqtt_username": os.getenv("MQTT_USERNAME"),
        "mqtt_password": os.getenv("MQTT_PASSWORD"),
        "mqtt_base_topic": env_str("MQTT_BASE_TOPIC", "sungrow/sh5.0rs"),
        "mqtt_discovery_enabled": env_str("MQTT_DISCOVERY_ENABLED", "true").lower() in {"1", "true", "yes", "on"},
        "mqtt_discovery_prefix": env_str("MQTT_DISCOVERY_PREFIX", "homeassistant"),
        "mqtt_discovery_device_id": env_str("MQTT_DISCOVERY_DEVICE_ID", ""),
        "mqtt_discovery_device_name": env_str("MQTT_DISCOVERY_DEVICE_NAME", "Sungrow Inverter"),
        "mqtt_discovery_device_model": env_str("MQTT_DISCOVERY_DEVICE_MODEL", ""),
        "log_level": env_str("LOG_LEVEL", "INFO").upper(),
        "healthcheck_port": env_int("HEALTHCHECK_PORT", 8080),
        "mqtt_tls": env_str("MQTT_TLS", "false").lower() in {"1", "true", "yes", "on"},
        "debug_mode": env_str("DEBUG_MODE", "false").lower() in {"1", "true", "yes", "on"},
    }
