import logging
import unittest
from unittest.mock import MagicMock

import shared.registers as reg_catalog
from app.poller import NoValidValuesError, poll_and_publish, publish_status_quietly, select_registers


def register_by_name(name):
    return next(register for register in reg_catalog.READ_REGISTERS if register.name == name)


class PollAndPublishTests(unittest.TestCase):
    REGISTERS = [register_by_name("Battery level (SOC)"), register_by_name("Battery state of health")]

    def poll(self, results, publisher):
        client = MagicMock()
        client.read_many.return_value = results
        return poll_and_publish(client, self.REGISTERS, publisher, None, "sungrow", logging.getLogger("test"),
                                delay_seconds=0)

    def test_cycle_where_every_register_failed_is_not_a_success(self):
        # This is what kept the container "healthy" for days while it published nothing.
        publisher = MagicMock()
        results = {register.name: (None, "[Errno 32] Broken pipe") for register in self.REGISTERS}

        with self.assertLogs("test", level="WARNING"), self.assertRaises(NoValidValuesError):
            self.poll(results, publisher)

        publisher.publish.assert_not_called()

    def test_invalid_values_alone_are_not_a_success(self):
        publisher = MagicMock()
        results = {register.name: (float("nan"), None) for register in self.REGISTERS}

        with self.assertLogs("test", level="WARNING"), self.assertRaises(NoValidValuesError):
            self.poll(results, publisher)

    def test_partial_failure_still_publishes_the_good_values(self):
        publisher = MagicMock()
        results = {
            "Battery level (SOC)": (55.0, None),
            "Battery state of health": (None, "Modbus error"),
        }

        with self.assertLogs("test", level="WARNING"):
            published = self.poll(results, publisher)

        self.assertEqual(published, 1)
        publisher.publish.assert_called_once_with("sungrow/battery/battery_level_soc", 55.0, retain=True)


class PublishStatusQuietlyTests(unittest.TestCase):
    def test_broker_outage_does_not_escape_the_failure_path(self):
        publisher = MagicMock()
        publisher.publish.side_effect = RuntimeError("not connected")

        with self.assertLogs("test", level="WARNING") as captured:
            publish_status_quietly(publisher, "sungrow/status", "offline", logging.getLogger("test"))

        self.assertIn("status_publish_failed", captured.output[0])

    def test_successful_publish_is_retained(self):
        publisher = MagicMock()

        publish_status_quietly(publisher, "sungrow/status", "offline", logging.getLogger("test"))

        publisher.publish.assert_called_once_with("sungrow/status", "offline", retain=True)


class SelectRegistersTests(unittest.TestCase):
    def test_named_categories_drop_meter_dependent_registers(self):
        names = [register.name for register in select_registers("grid")]

        self.assertIn("Phase A current", names)
        self.assertNotIn("Daily import energy", names)  # requires the inverter's own meter

    def test_all_keeps_every_register(self):
        self.assertTrue(len(select_registers("all")) > len(select_registers("battery")))


if __name__ == "__main__":
    unittest.main()
