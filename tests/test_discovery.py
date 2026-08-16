import json
import unittest
from unittest.mock import MagicMock

import shared.registers as reg_catalog
from app.discovery import DiscoveryAnnouncer, build_announcer, classify, ha_unit, register_state_topic


def register_by_name(name):
    return next(register for register in reg_catalog.READ_REGISTERS if register.name == name)


def announcer(publisher):
    return DiscoveryAnnouncer(
        publisher,
        "sungrow/sh5.0rs",
        "sungrow/sh5.0rs/status",
        "sungrow_sh5_0rs",
        "Sungrow SH5.0RS",
        "SH5.0RS",
    )


class TopicTests(unittest.TestCase):
    def test_state_topic_matches_published_layout(self):
        register = register_by_name("Total DC power (PV production)")

        self.assertEqual(
            register_state_topic("sungrow/sh5.0rs/", register),
            "sungrow/sh5.0rs/production/total_dc_power_pv_production",
        )

    def test_config_topic_is_per_device_and_object(self):
        publisher = MagicMock()

        topic = announcer(publisher)._config_topic("sensor", "battery_level_soc")

        self.assertEqual(topic, "homeassistant/sensor/sungrow_sh5_0rs/battery_level_soc/config")


class ClassifyTests(unittest.TestCase):
    def test_celsius_unit_is_translated(self):
        self.assertEqual(ha_unit("degC"), "°C")
        self.assertIsNone(ha_unit(""))

    def test_lifetime_energy_is_total_increasing(self):
        self.assertEqual(classify(register_by_name("Total PV Generation (lifetime)")), ("energy", "total_increasing"))

    def test_battery_capacity_is_not_a_counter(self):
        self.assertEqual(classify(register_by_name("Battery capacity")), ("energy_storage", "measurement"))

    def test_soc_gets_battery_device_class(self):
        self.assertEqual(classify(register_by_name("Battery level (SOC)")), ("battery", "measurement"))

    def test_state_of_health_is_a_plain_percentage(self):
        self.assertEqual(classify(register_by_name("Battery state of health")), (None, "measurement"))

    def test_code_registers_have_no_unit_or_classes(self):
        self.assertEqual(classify(register_by_name("Running state")), (None, None))


class AnnounceTests(unittest.TestCase):
    def test_announce_publishes_retained_json_config(self):
        publisher = MagicMock()

        self.assertTrue(announcer(publisher).announce_register(register_by_name("Battery level (SOC)")))

        topic, payload = publisher.publish.call_args.args
        self.assertEqual(topic, "homeassistant/sensor/sungrow_sh5_0rs/battery_level_soc/config")
        self.assertTrue(publisher.publish.call_args.kwargs["retain"])

        config = json.loads(payload)
        self.assertEqual(config["state_topic"], "sungrow/sh5.0rs/battery/battery_level_soc")
        self.assertEqual(config["unit_of_measurement"], "%")
        self.assertEqual(config["availability_topic"], "sungrow/sh5.0rs/status")
        self.assertEqual(config["unique_id"], "sungrow_sh5_0rs_battery_level_soc")
        self.assertEqual(config["device"]["identifiers"], ["sungrow_sh5_0rs"])

    def test_announce_is_published_only_once_per_register(self):
        publisher = MagicMock()
        instance = announcer(publisher)
        register = register_by_name("Battery level (SOC)")

        instance.announce_register(register)
        self.assertFalse(instance.announce_register(register))

        self.assertEqual(publisher.publish.call_count, 1)

    def test_every_read_register_produces_a_unique_id(self):
        publisher = MagicMock()
        instance = announcer(publisher)

        unique_ids = {instance.register_payload(register)["unique_id"] for register in reg_catalog.READ_REGISTERS}

        self.assertEqual(len(unique_ids), len(reg_catalog.READ_REGISTERS))

    def test_reset_allows_re_announcing_after_a_reconnect(self):
        publisher = MagicMock()
        instance = announcer(publisher)
        register = register_by_name("Battery level (SOC)")

        instance.announce_register(register)
        instance.reset()

        self.assertTrue(instance.announce_register(register))
        self.assertEqual(publisher.publish.call_count, 2)

    def test_clear_publishes_empty_payloads(self):
        publisher = MagicMock()
        registers = [register_by_name("Battery level (SOC)")]

        count = announcer(publisher).clear(registers)

        self.assertEqual(count, 4)
        self.assertEqual({call.args[1] for call in publisher.publish.call_args_list}, {""})


class BuildAnnouncerTests(unittest.TestCase):
    def _config(self, **overrides):
        config = {
            "mqtt_discovery_enabled": True,
            "mqtt_discovery_prefix": "homeassistant",
            "mqtt_discovery_device_id": "",
            "mqtt_discovery_device_name": "Sungrow Inverter",
            "mqtt_discovery_device_model": "",
        }
        config.update(overrides)
        return config

    def test_disabled_discovery_returns_none(self):
        self.assertIsNone(build_announcer(MagicMock(), self._config(mqtt_discovery_enabled=False),
                                          "sungrow/sh5.0rs", "sungrow/sh5.0rs/status"))

    def test_device_id_defaults_to_slug_of_base_topic(self):
        instance = build_announcer(MagicMock(), self._config(), "sungrow/sh5.0rs", "sungrow/sh5.0rs/status")

        self.assertEqual(instance.device_id, "sungrow_sh5_0rs")
        self.assertNotIn("model", instance.device)


if __name__ == "__main__":
    unittest.main()
