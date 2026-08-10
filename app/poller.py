#!/usr/bin/env python3
import logging
import os
import sys
import time
from datetime import datetime, timezone

from app.config import INTER_REGISTER_DELAY_SECONDS, BASE_FAILURE_THRESHOLD_FOR_BACKOFF, CIRCUIT_BREAKER_FAILURE_THRESHOLD, COOLDOWN_SECONDS, MAX_BACKOFF_INTERVAL_SECONDS, load_config
from app.healthcheck import HealthMonitor
from app.mqtt_client import MqttPublisher
from app.validation import is_meter_dependent_register, register_slug, validate_value

# The runtime depends on the validated catalog/client in the sibling shared folder.
try:
    import shared.registers as reg_catalog
    from shared.modbus_client import SungrowModbusClient
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
    try:
        import shared.registers as reg_catalog
        from shared.modbus_client import SungrowModbusClient
    except ImportError:
        raise SystemExit("Shared catalog/client files are required in the sibling 'shared' directory.")


def parse_categories(raw):
    if raw.lower() == "all":
        return ["all"]
    return [category.strip() for category in raw.split(",") if category.strip()]


def select_registers(raw_categories):
    categories = set(category.lower() for category in parse_categories(raw_categories))

    if "all" in categories:
        selected = list(reg_catalog.READ_REGISTERS)
    else:
        selected = [reg for reg in reg_catalog.READ_REGISTERS if reg.category.lower() in categories]

    if "all" not in categories and categories != {"all"}:
        selected = [reg for reg in selected if not is_meter_dependent_register(reg)]

    return selected


def main():
    config = load_config()
    logging.basicConfig(level=getattr(logging, config["log_level"], logging.INFO), format="%(asctime)s %(levelname)s %(message)s")
    logger = logging.getLogger("sungrow_poller")

    host = config["sungrow_host"]
    port = config["sungrow_port"]
    unit_id = config["sungrow_unit_id"]
    poll_interval = config["poll_interval_seconds"]
    base_topic = config["mqtt_base_topic"].rstrip("/")
    status_topic = f"{base_topic}/status"

    publisher = MqttPublisher(
        config["mqtt_host"],
        config["mqtt_port"],
        config["mqtt_username"],
        config["mqtt_password"],
        base_topic,
        status_topic,
        debug_mode=config.get("debug_mode", False),
        mqtt_tls=config.get("mqtt_tls", False),
    )
    health_monitor = HealthMonitor(poll_interval)
    health_server = health_monitor.start_http_server("0.0.0.0", config["healthcheck_port"])

    client = None
    consecutive_failures = 0

    try:
        publisher.connect()
    except Exception as exc:
        logger.exception("mqtt_connect_failed err=%s", exc)
        raise

    try:
        while True:
            cycle_started = time.monotonic()
            try:
                if client is None:
                    logger.info("opening_modbus_connection host=%s port=%s unit_id=%s", host, port, unit_id)
                    client = SungrowModbusClient(host, port=port, unit_id=unit_id)
                    client.connect()

                register_list = select_registers(config["register_categories"])
                logger.info("cycle_start register_count=%s", len(register_list))
                results = client.read_many(register_list)

                for index, register in enumerate(register_list):
                    value, error = results.get(register.name, (None, "missing"))
                    if error:
                        logger.warning("register_error name=%s error=%s", register.name, error)
                    elif not validate_value(register, value):
                        logger.warning("register_invalid name=%s value=%s", register.name, value)
                    else:
                        topic = f"{base_topic}/{register.category}/{register_slug(register.name)}"
                        publisher.publish(topic, value, retain=True)
                        logger.info("publish_success topic=%s value=%s", topic, value)

                    if index < len(register_list) - 1:
                        time.sleep(INTER_REGISTER_DELAY_SECONDS)

                last_success = datetime.now(timezone.utc).isoformat()
                health_monitor.record_success()
                publisher.publish(f"{base_topic}/status/last_success", last_success, retain=True)
                publisher.publish(f"{base_topic}/status/consecutive_failures", 0, retain=True)
                publisher.publish(status_topic, "online", retain=True)
                consecutive_failures = 0
                logger.info("cycle_success count=%s last_success=%s", len(register_list), last_success)

            except Exception as exc:
                consecutive_failures += 1
                logger.warning("cycle_failed consecutive_failures=%s err=%s", consecutive_failures, exc)
                publisher.publish(f"{base_topic}/status/consecutive_failures", consecutive_failures, retain=True)
                publisher.publish(status_topic, "offline", retain=True)

                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                    client = None

                if consecutive_failures >= CIRCUIT_BREAKER_FAILURE_THRESHOLD:
                    logger.warning("circuit_breaker_triggered cooldown_seconds=%s", COOLDOWN_SECONDS)
                    time.sleep(COOLDOWN_SECONDS)
                    consecutive_failures = 0
                    publisher.publish(f"{base_topic}/status/consecutive_failures", 0, retain=True)
                    logger.warning("circuit_breaker_reset")

            elapsed = time.monotonic() - cycle_started
            if consecutive_failures > 0:
                if consecutive_failures >= BASE_FAILURE_THRESHOLD_FOR_BACKOFF:
                    sleep_for = min(poll_interval * (2 ** (consecutive_failures - BASE_FAILURE_THRESHOLD_FOR_BACKOFF)), MAX_BACKOFF_INTERVAL_SECONDS)
                else:
                    sleep_for = poll_interval
            else:
                sleep_for = max(0.0, poll_interval - elapsed)

            if sleep_for > 0:
                logger.info("sleep_seconds=%s", sleep_for)
                time.sleep(sleep_for)
    finally:
        publisher.close()
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()
