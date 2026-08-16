"""
MQTT auto-discovery announcements for the published register values.

openHAB's MQTT binding ships the Home Assistant discovery convention
(org.openhab.binding.mqtt.homeassistant), so publishing retained config
topics under `homeassistant/...` makes the inverter appear in the openHAB
inbox as a single Thing with one ready-wired channel per value - no manual
Generic MQTT Thing / channel work. The same topics work unchanged in Home
Assistant itself.

Discovery topic layout:

    <prefix>/sensor/<device_id>/<object_id>/config
    <prefix>/binary_sensor/<device_id>/availability/config

Configs are announced lazily: a register is only announced the first time it
publishes a value that passed validation. That way registers the hardware
does not expose (Illegal Data Address) never become dead openHAB channels.
"""

import json
import logging

from app.validation import register_slug

DEFAULT_DISCOVERY_PREFIX = "homeassistant"

# Catalog units -> unit symbols openHAB / Home Assistant can parse.
UNIT_OVERRIDES = {
    "degC": "°C",
}

logger = logging.getLogger("discovery")


def register_state_topic(base_topic, register):
    return f"{base_topic.rstrip('/')}/{register.category}/{register_slug(register.name)}"


def ha_unit(unit):
    if not unit:
        return None
    return UNIT_OVERRIDES.get(unit, unit)


def classify(register):
    """Return (device_class, state_class) for a register."""
    unit = register.unit
    name = register.name.lower()

    if "power factor" in name:
        return "power_factor", "measurement"
    if unit in ("W", "kW"):
        return "power", "measurement"
    if unit == "var":
        return "reactive_power", "measurement"
    if unit == "kWh":
        # "capacity" registers report installed/usable storage size, not an
        # accumulating counter, so they must not be state_class total.
        if "capacity" in name:
            return "energy_storage", "measurement"
        return "energy", "total_increasing"
    if unit == "V":
        return "voltage", "measurement"
    if unit == "A":
        return "current", "measurement"
    if unit == "Hz":
        return "frequency", "measurement"
    if unit == "degC":
        return "temperature", "measurement"
    if unit == "s":
        return "duration", "measurement"
    if unit == "%":
        if "soc" in name or "level" in name:
            return "battery", "measurement"
        return None, "measurement"
    return None, None


def is_diagnostic(register):
    return register.category in ("device_info", "diagnostics", "status")


class DiscoveryAnnouncer:
    def __init__(self, publisher, base_topic, status_topic, device_id, device_name,
                 device_model, device_manufacturer="Sungrow", prefix=DEFAULT_DISCOVERY_PREFIX):
        self.publisher = publisher
        self.base_topic = base_topic.rstrip("/")
        self.status_topic = status_topic
        self.device_id = device_id
        self.prefix = prefix.rstrip("/")
        self.device = {
            "identifiers": [device_id],
            "name": device_name,
            "manufacturer": device_manufacturer,
        }
        if device_model:
            self.device["model"] = device_model
        self._announced = set()

    def _config_topic(self, component, object_id):
        return f"{self.prefix}/{component}/{self.device_id}/{object_id}/config"

    def _availability(self):
        return {
            "availability_topic": self.status_topic,
            "payload_available": "online",
            "payload_not_available": "offline",
        }

    def _publish_config(self, component, object_id, payload):
        topic = self._config_topic(component, object_id)
        self.publisher.publish(topic, json.dumps(payload, ensure_ascii=False), retain=True)
        logger.info("discovery_published component=%s object_id=%s", component, object_id)

    def announce_device(self):
        """Announce the LWT and the poller's own status topics."""
        self._publish_config("binary_sensor", "availability", {
            "name": "Availability",
            "unique_id": f"{self.device_id}_availability",
            "object_id": f"{self.device_id}_availability",
            "state_topic": self.status_topic,
            "payload_on": "online",
            "payload_off": "offline",
            "device_class": "connectivity",
            "entity_category": "diagnostic",
            "device": self.device,
        })

        self._publish_config("sensor", "last_success", {
            "name": "Last successful poll",
            "unique_id": f"{self.device_id}_last_success",
            "object_id": f"{self.device_id}_last_success",
            "state_topic": f"{self.base_topic}/status/last_success",
            "device_class": "timestamp",
            "entity_category": "diagnostic",
            "device": self.device,
        })

        self._publish_config("sensor", "consecutive_failures", {
            "name": "Consecutive failures",
            "unique_id": f"{self.device_id}_consecutive_failures",
            "object_id": f"{self.device_id}_consecutive_failures",
            "state_topic": f"{self.base_topic}/status/consecutive_failures",
            "state_class": "measurement",
            "entity_category": "diagnostic",
            "device": self.device,
        })

    def register_payload(self, register):
        slug = register_slug(register.name)
        device_class, state_class = classify(register)
        unit = ha_unit(register.unit)

        payload = {
            "name": register.name,
            "unique_id": f"{self.device_id}_{slug}",
            "object_id": f"{self.device_id}_{slug}",
            "state_topic": register_state_topic(self.base_topic, register),
            "device": self.device,
        }
        payload.update(self._availability())
        if unit:
            payload["unit_of_measurement"] = unit
        if device_class:
            payload["device_class"] = device_class
        if state_class:
            payload["state_class"] = state_class
        if is_diagnostic(register):
            payload["entity_category"] = "diagnostic"
        return payload

    def announce_register(self, register):
        """Announce a register once; later calls for the same register are no-ops."""
        slug = register_slug(register.name)
        if slug in self._announced:
            return False
        self._publish_config("sensor", slug, self.register_payload(register))
        self._announced.add(slug)
        return True

    def announce_registers(self, registers):
        return sum(1 for register in registers if self.announce_register(register))

    def reset(self):
        """Forget what was announced, so the next publish re-announces it.

        Needed after an MQTT reconnect: a broker without retained-message
        persistence drops every config when it restarts.
        """
        self._announced.clear()

    def clear(self, registers):
        """Remove discovery configs by publishing empty retained payloads."""
        removed = 0
        for object_id in ("availability",):
            self.publisher.publish(self._config_topic("binary_sensor", object_id), "", retain=True)
            removed += 1
        for object_id in ("last_success", "consecutive_failures"):
            self.publisher.publish(self._config_topic("sensor", object_id), "", retain=True)
            removed += 1
        for register in registers:
            self.publisher.publish(self._config_topic("sensor", register_slug(register.name)), "", retain=True)
            removed += 1
        self._announced.clear()
        return removed


def build_announcer(publisher, config, base_topic, status_topic):
    """Create an announcer from a loaded config, or None when discovery is off."""
    if not config.get("mqtt_discovery_enabled", True):
        return None
    return DiscoveryAnnouncer(
        publisher,
        base_topic,
        status_topic,
        config["mqtt_discovery_device_id"] or register_slug(base_topic),
        config["mqtt_discovery_device_name"],
        config["mqtt_discovery_device_model"],
        prefix=config["mqtt_discovery_prefix"],
    )


def _cli():
    """Publish or remove every discovery config without running the poller."""
    import argparse

    from app.config import load_config
    from app.mqtt_client import MqttPublisher
    from app.poller import select_registers

    parser = argparse.ArgumentParser(description="Manage MQTT auto-discovery configs")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--publish-all", action="store_true",
                       help="announce every selected register up front, even unverified ones")
    group.add_argument("--clear", action="store_true",
                       help="remove all discovery configs for this device")
    args = parser.parse_args()

    config = load_config()
    logging.basicConfig(level=getattr(logging, config["log_level"], logging.INFO),
                        format="%(asctime)s %(levelname)s %(message)s")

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
        client_id="sungrow-discovery",
        publish_status=False,
    )
    publisher.connect()
    try:
        announcer = DiscoveryAnnouncer(
            publisher,
            base_topic,
            status_topic,
            config["mqtt_discovery_device_id"] or register_slug(base_topic),
            config["mqtt_discovery_device_name"],
            config["mqtt_discovery_device_model"],
            prefix=config["mqtt_discovery_prefix"],
        )
        registers = select_registers(config["register_categories"])
        if args.clear:
            count = announcer.clear(registers)
            # Nothing is on the broker until the PUBACKs land, and this process
            # exits immediately afterwards.
            publisher.flush()
            logger.info("discovery_cleared count=%s", count)
        else:
            announcer.announce_device()
            count = announcer.announce_registers(registers)
            publisher.flush()
            logger.info("discovery_announced count=%s", count)
    finally:
        publisher.close()


if __name__ == "__main__":
    _cli()
