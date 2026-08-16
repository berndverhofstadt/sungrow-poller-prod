import logging
import unittest
from unittest.mock import MagicMock

from app.poller import publish_status_quietly, select_registers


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
