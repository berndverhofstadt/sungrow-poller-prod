#!/usr/bin/env python3
import logging
import os
import sys
import time
from datetime import datetime, timezone

from app.config import INTER_REGISTER_DELAY_SECONDS, BASE_FAILURE_THRESHOLD_FOR_BACKOFF, CIRCUIT_BREAKER_FAILURE_THRESHOLD, COOLDOWN_SECONDS, MAX_BACKOFF_INTERVAL_SECONDS, load_config
from app.discovery import build_announcer, register_state_topic
from app.healthcheck import HealthMonitor
from app.mqtt_client import MqttPublisher
from app.validation import is_meter_dependent_register, validate_value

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


MQTT_STARTUP_LOG_INTERVAL_SECONDS = 30


class NoValidValuesError(RuntimeError):
    """A poll cycle produced nothing publishable, so it must not count as a success."""


def parse_categories(raw):
    if raw.lower() == "all":
        return ["all"]
    return [category.strip() for category in raw.split(",") if category.strip()]


def publish_status_quietly(publisher, topic, value, logger):
    """Publish a status topic without letting an MQTT outage kill the poll loop.

    The failure path runs precisely when the broker may be unreachable, so a
    raising publish there would escape the except block and end the process.
    """
    try:
        publisher.publish(topic, value, retain=True)
    except Exception as exc:
        logger.warning("status_publish_failed topic=%s err=%s", topic, exc)


def select_registers(raw_categories):
    categories = set(category.lower() for category in parse_categories(raw_categories))

    if "all" in categories:
        selected = list(reg_catalog.READ_REGISTERS)
    else:
        selected = [reg for reg in reg_catalog.READ_REGISTERS if reg.category.lower() in categories]

    if "all" not in categories and categories != {"all"}:
        selected = [reg for reg in selected if not is_meter_dependent_register(reg)]

    return selected


def poll_and_publish(client, register_list, publisher, announcer, base_topic, logger,
                     delay_seconds=INTER_REGISTER_DELAY_SECONDS):
    """Read every register once and publish the values that pass validation.

    Returns how many values were published. Raises NoValidValuesError when
    there were none: a cycle in which the inverter answered nothing usable is
    a failed cycle, whatever the reason, so it goes through the failure path
    (reconnect, backoff, offline status) instead of reporting healthy.
    """
    results = client.read_many(register_list)
    published = 0

    for index, register in enumerate(register_list):
        value, error = results.get(register.name, (None, "missing"))
        if error:
            logger.warning("register_error name=%s error=%s", register.name, error)
        elif not validate_value(register, value):
            logger.warning("register_invalid name=%s value=%s", register.name, value)
        else:
            # Announce before the first value so subscribers already
            # have the channel definition when the state arrives.
            if announcer is not None:
                try:
                    announcer.announce_register(register)
                except Exception as exc:
                    logger.warning("discovery_announce_failed name=%s err=%s", register.name, exc)

            topic = register_state_topic(base_topic, register)
            publisher.publish(topic, value, retain=True)
            published += 1
            logger.info("publish_success topic=%s value=%s", topic, value)

        if index < len(register_list) - 1:
            time.sleep(delay_seconds)

    if published == 0:
        raise NoValidValuesError(f"no valid register values this cycle (registers={len(register_list)})")
    return published


def wait_for_broker(publisher, host, port, logger):
    """Block until the broker accepts the connection; paho retries in the background."""
    publisher.start()
    while not publisher.wait_until_connected(MQTT_STARTUP_LOG_INTERVAL_SECONDS):
        logger.warning("mqtt_waiting_for_broker host=%s port=%s", host, port)
    try:
        publisher.announce_online()
    except Exception as exc:
        # The broker dropped again straight away; every successful cycle
        # publishes "online" anyway, so carry on.
        logger.warning("status_publish_failed topic=%s err=%s", publisher.status_topic, exc)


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

    # Never exit because the broker is missing: after a host reboot this
    # container can start before the broker's, and a restart policy with a
    # retry limit gives up within seconds.
    wait_for_broker(publisher, config["mqtt_host"], config["mqtt_port"], logger)

    # Auto-discovery is best effort: never let it stop values from flowing.
    announcer = build_announcer(publisher, config, base_topic, status_topic)
    announced_generation = 0

    try:
        while True:
            cycle_started = time.monotonic()
            try:
                # Re-announce after every (re)connect: brokers without retained
                # message persistence lose the configs when they restart.
                if announcer is not None and publisher.connect_count != announced_generation:
                    announced_generation = publisher.connect_count
                    try:
                        announcer.reset()
                        announcer.announce_device()
                    except Exception as exc:
                        logger.warning("discovery_device_announce_failed err=%s", exc)

                if client is None:
                    logger.info("opening_modbus_connection host=%s port=%s unit_id=%s", host, port, unit_id)
                    client = SungrowModbusClient(host, port=port, unit_id=unit_id)
                    if not client.connect():
                        raise ConnectionError(f"Modbus connect failed host={host} port={port}")

                register_list = select_registers(config["register_categories"])
                logger.info("cycle_start register_count=%s", len(register_list))
                published = poll_and_publish(client, register_list, publisher, announcer, base_topic, logger)

                last_success = datetime.now(timezone.utc).isoformat()
                health_monitor.record_success()
                publisher.publish(f"{base_topic}/status/last_success", last_success, retain=True)
                publisher.publish(f"{base_topic}/status/consecutive_failures", 0, retain=True)
                publisher.publish(status_topic, "online", retain=True)
                consecutive_failures = 0
                logger.info("cycle_success published=%s registers=%s last_success=%s", published, len(register_list), last_success)

            except Exception as exc:
                consecutive_failures += 1
                logger.warning("cycle_failed consecutive_failures=%s err=%s", consecutive_failures, exc)
                publish_status_quietly(publisher, f"{base_topic}/status/consecutive_failures", consecutive_failures, logger)
                publish_status_quietly(publisher, status_topic, "offline", logger)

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
                    publish_status_quietly(publisher, f"{base_topic}/status/consecutive_failures", 0, logger)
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
