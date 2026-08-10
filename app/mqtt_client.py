import logging
import ssl
import threading

try:
    import paho.mqtt.client as mqtt
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("Missing dependency: install requirements.txt") from exc


class MqttPublisher:
    def __init__(self, host, port, username, password, base_topic, status_topic, debug_mode=False, mqtt_tls=None):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.base_topic = base_topic.rstrip("/")
        self.status_topic = status_topic
        self.debug_mode = debug_mode
        self._connected = threading.Event()
        self._connect_timeout_seconds = 10
        if mqtt_tls is None:
            mqtt_tls = port in (8883, 8884, 443)
        self.mqtt_tls = bool(mqtt_tls)
        self.client = mqtt.Client(client_id="sungrow-poller")
        self.client.enable_logger(logging.getLogger("mqtt"))
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        if self.mqtt_tls:
            self.client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        if username not in (None, ""):
            self.client.username_pw_set(username, password)
        self.client.will_set(self.status_topic, payload="offline", qos=1, retain=True)

    def _on_connect(self, client, userdata, flags, rc):
        self._connected.set()

    def _on_disconnect(self, client, userdata, rc):
        self._connected.clear()

    def connect(self):
        self.client.connect(self.host, self.port, keepalive=30)
        self.client.loop_start()
        if not self._connected.wait(timeout=self._connect_timeout_seconds):
            raise RuntimeError(f"MQTT connect timeout for host={self.host} port={self.port}")
        self.publish(self.status_topic, "online", retain=True)

    def publish(self, topic, payload, retain=True):
        if self.debug_mode:
            logging.getLogger("mqtt").warning("mqtt_debug_mode_active topic=%s payload=%s", topic, payload)
            return

        if not self.client.is_connected():
            raise RuntimeError(f"MQTT publish failed for topic {topic}: not connected")

        result, _ = self.client.publish(topic, str(payload), qos=1, retain=retain)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish failed for topic {topic}: rc={result}")

    def close(self):
        try:
            if self.client.is_connected():
                self.publish(self.status_topic, "offline", retain=True)
        except Exception:
            pass
        self.client.loop_stop()
        self.client.disconnect()
        self._connected.clear()
