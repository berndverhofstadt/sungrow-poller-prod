import os
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.config import load_config
from app.mqtt_client import MqttPublisher


class LoadConfigEnvFileTests(unittest.TestCase):
    def test_load_config_reads_dotenv_when_environment_is_missing(self):
        original = {key: os.environ.get(key) for key in ["SUNGROW_HOST", "MQTT_HOST"]}
        try:
            for key in ["SUNGROW_HOST", "MQTT_HOST"]:
                os.environ.pop(key, None)

            root = Path(__file__).resolve().parents[1]
            env_path = root / ".env"
            self.assertTrue(env_path.exists(), "Expected .env to exist for local startup")

            config = load_config()
            self.assertEqual(config["sungrow_host"], os.getenv("SUNGROW_HOST"))
            self.assertEqual(config["mqtt_host"], os.getenv("MQTT_HOST"))
        finally:
            for key, value in original.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value



class MqttPublisherTests(unittest.TestCase):
    @patch("app.mqtt_client.mqtt.Client")
    def test_secure_port_enables_tls(self, mock_client_cls):
        mock_client = mock_client_cls.return_value

        MqttPublisher("mqtt.example.com", 8883, "user", "pass", "sungrow", "sungrow/status")

        mock_client.tls_set.assert_called_once()

    @patch("app.mqtt_client.mqtt.Client")
    def test_connect_sets_connected_state(self, mock_client_cls):
        publisher = MqttPublisher("mqtt.example.com", 1883, "user", "pass", "sungrow", "sungrow/status")

        publisher._on_connect(mock_client_cls.return_value, None, None, 0)

        self.assertTrue(publisher._connected.is_set())

    @patch("app.mqtt_client.mqtt.Client")
    def test_debug_mode_skips_publish_validation(self, mock_client_cls):
        mock_client = mock_client_cls.return_value
        mock_client.publish.return_value = (99, None)

        publisher = MqttPublisher(
            "mqtt.example.com",
            1883,
            "user",
            "pass",
            "sungrow",
            "sungrow/status",
            debug_mode=True,
        )

        publisher.publish("sungrow/test", "value", retain=True)

        mock_client.publish.assert_not_called()

    @patch("app.mqtt_client.mqtt.Client")
    def test_flush_waits_for_unacknowledged_publishes(self, mock_client_cls):
        mock_client = mock_client_cls.return_value
        mock_client.is_connected.return_value = True
        info = MagicMock(rc=0)
        info.is_published.return_value = False
        mock_client.publish.return_value = info

        publisher = MqttPublisher("mqtt.example.com", 1883, "user", "pass", "sungrow", "sungrow/status")
        publisher.publish("sungrow/test", "value", retain=True)
        publisher.flush()

        info.wait_for_publish.assert_called_once()
        self.assertEqual(publisher._pending, [])

    @patch("app.mqtt_client.mqtt.Client")
    def test_acknowledged_publishes_are_not_retained_for_flush(self, mock_client_cls):
        mock_client = mock_client_cls.return_value
        mock_client.is_connected.return_value = True
        info = MagicMock(rc=0)
        info.is_published.return_value = True
        mock_client.publish.return_value = info

        publisher = MqttPublisher("mqtt.example.com", 1883, "user", "pass", "sungrow", "sungrow/status")
        for _ in range(5):
            publisher.publish("sungrow/test", "value", retain=True)

        self.assertEqual(len(publisher._pending), 1)


if __name__ == "__main__":
    unittest.main()
