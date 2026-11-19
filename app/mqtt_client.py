import logging
import ssl
import threading
import time

try:
    import paho.mqtt.client as mqtt
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("Missing dependency: install requirements.txt") from exc


class MqttPublisher:
    def __init__(self, host, port, username, password, base_topic, status_topic, debug_mode=False, mqtt_tls=None,
                 client_id="sungrow-poller", publish_status=True):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.base_topic = base_topic.rstrip("/")
        self.status_topic = status_topic
        self.debug_mode = debug_mode
        # Side tools (see app/discovery.py) must not own the LWT/status topic of
        # a running poller, so they connect with publish_status=False.
        self.publish_status = publish_status
        self._connected = threading.Event()
        self._connect_timeout_seconds = 10
        self._flush_timeout_seconds = 10
        # QoS 1 publishes are only on the broker once their PUBACK arrives, so
        # anything that disconnects right after publishing must flush() first.
        self._pending = []
        # Bumped on every (re)connect. A broker without retained-message
        # persistence loses everything on restart, so callers watch this to know
        # when retained topics have to be published again.
        self.connect_count = 0
        if mqtt_tls is None:
            mqtt_tls = port in (8883, 8884, 443)
        self.mqtt_tls = bool(mqtt_tls)
        self.client = mqtt.Client(client_id=client_id)
        self.client.enable_logger(logging.getLogger("mqtt"))
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        if self.mqtt_tls:
            self.client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
        if username not in (None, ""):
            self.client.username_pw_set(username, password)
        if self.publish_status:
            self.client.will_set(self.status_topic, payload="offline", qos=1, retain=True)

    def _on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            # paho calls on_connect for a refused CONNACK too (bad credentials,
            # client id rejected, ...). That is not a usable connection.
            logging.getLogger("mqtt").warning("mqtt_connect_refused host=%s port=%s rc=%s", self.host, self.port, rc)
            return
        self.connect_count += 1
        logging.getLogger("mqtt").info("mqtt_connected host=%s port=%s", self.host, self.port)
        self._connected.set()

    def _on_disconnect(self, client, userdata, rc):
        self._connected.clear()
        if rc != 0:
            logging.getLogger("mqtt").warning("mqtt_disconnected rc=%s reconnecting_in_background=true", rc)

    def start(self):
        """Start connecting in paho's network thread and return immediately.

        paho keeps retrying in the background, with backoff, until close():
        an unreachable broker, refused connections and names that do not
        resolve yet (Docker DNS before the broker container is up) included.
        """
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def wait_until_connected(self, timeout):
        return self._connected.wait(timeout=timeout)

    def announce_online(self):
        if self.publish_status:
            self.publish(self.status_topic, "online", retain=True)

    def connect(self):
        """Connect and fail fast if the broker is not there, for one-shot tools."""
        self.start()
        if not self.wait_until_connected(self._connect_timeout_seconds):
            self.client.loop_stop()
            raise RuntimeError(f"MQTT connect timeout for host={self.host} port={self.port}")
        self.announce_online()

    def publish(self, topic, payload, retain=True):
        if self.debug_mode:
            logging.getLogger("mqtt").warning("mqtt_debug_mode_active topic=%s payload=%s", topic, payload)
            return None

        if not self.client.is_connected():
            raise RuntimeError(f"MQTT publish failed for topic {topic}: not connected")

        info = self.client.publish(topic, str(payload), qos=1, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT publish failed for topic {topic}: rc={info.rc}")

        # Drop already-acknowledged messages so a long-running poller does not
        # accumulate them, and keep the rest for flush().
        self._pending = [pending for pending in self._pending if not pending.is_published()]
        self._pending.append(info)
        return info

    def flush(self, timeout=None):
        """Block until every queued publish has been acknowledged by the broker."""
        deadline = time.monotonic() + (self._flush_timeout_seconds if timeout is None else timeout)
        pending, self._pending = self._pending, []
        for info in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"MQTT flush timeout with {len(pending)} message(s) queued")
            info.wait_for_publish(timeout=remaining)

    def close(self):
        try:
            if self.publish_status and self.client.is_connected():
                self.publish(self.status_topic, "offline", retain=True)
            self.flush()
        except Exception as exc:
            logging.getLogger("mqtt").warning("mqtt_flush_on_close_failed err=%s", exc)
        self.client.loop_stop()
        self.client.disconnect()
        self._connected.clear()
