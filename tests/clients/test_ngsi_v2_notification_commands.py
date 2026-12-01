"""Integration tests for notification-based NGSIv2 commands (issue #506).

These tests use the real Orion Context Broker and MQTT broker configured in
``tests.config.settings``. They deliberately do NOT use mocks.

WARNING: setUp() and tearDown() clear the configured FIWARE test service/path.
Run only against the dedicated CI test tenant (not production or a shared tenant).
Do not run this test class in parallel with other tests using that tenant.
"""

import json
import queue
import threading
import time
import unittest
import uuid
from contextlib import contextmanager

import paho.mqtt.client as mqtt

from filip.clients.ngsi_v2 import ContextBrokerClient
from filip.clients.ngsi_v2.notification_commands import NotificationCommandWrapper
from filip.models.base import FiwareHeader
from filip.models.ngsi_v2.context import ContextEntity
from filip.models.ngsi_v2.notification_commands import NotificationCommandConfig
from filip.utils.cleanup import clear_all
from tests.config import settings


@contextmanager
def mqtt_receiver(topic):
    """Subscribe to a real MQTT broker and yield a queue of received payloads.

    ``MQTT_BROKER_URL`` is reachable by the test runner. Orion uses the distinct
    ``MQTT_BROKER_URL_INTERNAL`` endpoint in the command configuration.
    """
    subscribed = threading.Event()
    received = queue.Queue()
    connection_errors = []

    def on_connect(client, userdata, flags, reason_code, properties=None):
        if reason_code != 0:
            connection_errors.append(str(reason_code))
            subscribed.set()
            return
        client.subscribe(topic, qos=1)

    def on_subscribe(client, userdata, mid, reason_codes, properties=None):
        subscribed.set()

    def on_message(client, userdata, message):
        received.put(bytes(message.payload))

    client = mqtt.Client(
        client_id=f"filip-notify-test-{uuid.uuid4().hex[:12]}",
        protocol=mqtt.MQTTv5,
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        transport="tcp",
    )
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message

    broker_url = settings.MQTT_BROKER_URL
    client.connect(
        host=broker_url.host,
        port=broker_url.port or 1883,
        keepalive=30,
    )
    client.loop_start()
    try:
        if not subscribed.wait(timeout=10):
            raise AssertionError(
                f"MQTT subscribe timed out for topic {topic!r} " f"via {broker_url}"
            )
        if connection_errors:
            raise AssertionError(
                "MQTT broker rejected the connection: " + ", ".join(connection_errors)
            )
        yield received
    finally:
        client.disconnect()
        client.loop_stop()


class TestNotificationCommandIntegration(unittest.TestCase):
    """Exercise the complete wrapper against real FIWARE services."""

    def setUp(self):
        self.fiware_header = FiwareHeader(
            service=settings.FIWARE_SERVICE,
            service_path=settings.FIWARE_SERVICEPATH,
        )
        # Same FIWARE test-tenant cleanup pattern as test_ngsi_v2_cb.py.
        clear_all(
            fiware_header=self.fiware_header,
            cb_url=settings.CB_URL,
            iota_url=settings.IOTA_JSON_URL,
        )
        self.cb_client = ContextBrokerClient(
            url=settings.CB_URL,
            fiware_header=self.fiware_header,
        )
        self.entity_id = f"notification_cmd_test_{uuid.uuid4().hex[:10]}"
        self.entity_type = "TestDevice"
        self.attribute_name = "desiredMode"
        self.topic = f"devices/{self.entity_id}/commands"

        self.cb_client.post_entity(
            ContextEntity(
                id=self.entity_id,
                type=self.entity_type,
                desiredMode={"type": "Text", "value": "OFF"},
            )
        )

    def tearDown(self):
        try:
            self.cb_client.close()
        finally:
            clear_all(
                fiware_header=self.fiware_header,
                cb_url=settings.CB_URL,
                iota_url=settings.IOTA_JSON_URL,
            )

    def make_config(self, **overrides):
        """Use the MQTT endpoint reachable FROM Orion, not from Python."""
        options = {
            "name": "set_mode",
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "attribute": self.attribute_name,
            "attribute_type": "Text",
            "endpoint": str(settings.MQTT_BROKER_URL_INTERNAL),
            "topic": self.topic,
            "payload_mode": "value",
            "qos": 1,
            "throttling": 0,
            "forced_update": True,
        }
        options.update(overrides)
        return NotificationCommandConfig(**options)

    @staticmethod
    def wait_for_payload(messages, predicate, timeout=12):
        """Wait for the requested MQTT message, ignoring unrelated messages."""
        deadline = time.monotonic() + timeout
        seen = []
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                payload = messages.get(timeout=max(0.01, remaining))
            except queue.Empty:
                break
            seen.append(payload)
            if predicate(payload):
                return payload
        raise AssertionError(f"Expected MQTT payload not received; got {seen!r}")

    def wait_for_sent_count(self, subscription_id, minimum, timeout=12):
        """Poll Orion until it reports enough notification attempts."""
        deadline = time.monotonic() + timeout
        last_count = 0
        while time.monotonic() < deadline:
            subscription = self.cb_client.get_subscription(subscription_id)
            last_count = subscription.notification.timesSent or 0
            if last_count >= minimum:
                return last_count
            time.sleep(0.25)
        self.fail(
            f"Orion reported only {last_count} notification sends; "
            f"expected at least {minimum}"
        )

    def test_register_creates_remote_subscription(self):
        """register() creates a real Orion subscription and caches its ID."""
        config = self.make_config()
        wrapper = NotificationCommandWrapper(self.cb_client)

        subscription_id = wrapper.register(config)
        remote = self.cb_client.get_subscription(subscription_id)

        self.assertEqual(wrapper.get_subscription_id("set_mode"), subscription_id)
        self.assertEqual(remote.id, subscription_id)
        self.assertEqual(remote.subject.entities[0].id, self.entity_id)
        self.assertEqual(remote.subject.entities[0].type, self.entity_type)
        self.assertEqual(remote.subject.condition.attrs, ["desiredMode"])
        self.assertEqual(remote.notification.attrs, ["desiredMode"])
        self.assertEqual(remote.notification.mqttCustom.topic, self.topic)
        self.assertEqual(remote.notification.mqttCustom.payload, "${desiredMode}")
        self.assertEqual(remote.notification.mqttCustom.qos, 1)

    def test_attach_existing_subscription_by_id(self):
        """A new wrapper instance can attach without another remote POST."""
        config = self.make_config()
        created_id = NotificationCommandWrapper(self.cb_client).register(config)
        count_before = len(self.cb_client.get_subscription_list())

        restarted_wrapper = NotificationCommandWrapper(self.cb_client)
        attached_id = restarted_wrapper.attach(config, subscription_id=created_id)
        restarted_wrapper.send("set_mode", "ON")

        self.assertEqual(attached_id, created_id)
        self.assertEqual(len(self.cb_client.get_subscription_list()), count_before)
        self.assertEqual(
            self.cb_client.get_attribute_value(
                entity_id=self.entity_id,
                attr_name="desiredMode",
            ),
            "ON",
        )

    def test_attach_finds_existing_subscription(self):
        """attach(config) discovers the matching subscription in Orion."""
        config = self.make_config()
        original = NotificationCommandWrapper(self.cb_client)
        subscription_id = original.register(config)

        restarted_wrapper = NotificationCommandWrapper(self.cb_client)
        found_id = restarted_wrapper.attach(config)
        restarted_wrapper.send("set_mode", "OFF")

        self.assertEqual(found_id, subscription_id)
        self.assertEqual(
            restarted_wrapper.get_subscription_id("set_mode"), subscription_id
        )
        self.assertEqual(
            self.cb_client.get_attribute_value(
                entity_id=self.entity_id,
                attr_name="desiredMode",
            ),
            "OFF",
        )
        self.assertEqual(len(self.cb_client.get_subscription_list()), 1)

    def test_attach_rejects_different_topic(self):
        """An existing subscription may not silently target another device."""
        config = self.make_config()
        subscription_id = NotificationCommandWrapper(self.cb_client).register(config)
        changed_config = self.make_config(topic="devices/other/commands")

        restarted_wrapper = NotificationCommandWrapper(self.cb_client)
        with self.assertRaisesRegex(ValueError, "topic"):
            restarted_wrapper.attach(changed_config, subscription_id)
        self.assertEqual(len(self.cb_client.get_subscription_list()), 1)

    def test_send_multiple_values_and_forced_update(self):
        """The same command value can trigger the subscription repeatedly."""
        wrapper = NotificationCommandWrapper(self.cb_client)
        subscription_id = wrapper.register(self.make_config())
        before = self.cb_client.get_subscription(subscription_id)
        count = before.notification.timesSent or 0

        wrapper.send("set_mode", "ON")
        count = self.wait_for_sent_count(subscription_id, count + 1)
        self.assertEqual(
            self.cb_client.get_attribute_value(
                entity_id=self.entity_id, attr_name="desiredMode"
            ),
            "ON",
        )

        wrapper.send("set_mode", "ON")
        self.wait_for_sent_count(subscription_id, count + 1)

    def test_unregister_local_keeps_remote_subscription(self):
        """A locally forgotten command can be attached again."""
        config = self.make_config()
        wrapper = NotificationCommandWrapper(self.cb_client)
        subscription_id = wrapper.register(config)

        wrapper.unregister("set_mode")
        with self.assertRaises(KeyError):
            wrapper.send("set_mode", "ON")

        self.assertEqual(
            self.cb_client.get_subscription(subscription_id).id, subscription_id
        )
        replacement = NotificationCommandWrapper(self.cb_client)
        self.assertEqual(replacement.attach(config, subscription_id), subscription_id)
        replacement.send("set_mode", "ON")
        self.assertEqual(
            self.cb_client.get_attribute_value(
                entity_id=self.entity_id, attr_name="desiredMode"
            ),
            "ON",
        )

    def test_unregister_can_delete_remote_subscription(self):
        """Explicit deletion removes the subscription from Orion."""
        wrapper = NotificationCommandWrapper(self.cb_client)
        subscription_id = wrapper.register(self.make_config())

        wrapper.unregister("set_mode", delete_remote=True)
        remote_ids = {s.id for s in self.cb_client.get_subscription_list()}

        self.assertNotIn(subscription_id, remote_ids)
        with self.assertRaises(KeyError):
            wrapper.get_subscription_id("set_mode")

    def test_mqtt_value_notification_is_received(self):
        """Check real MQTT payload: Orion -> broker -> Python subscriber."""
        wrapper = NotificationCommandWrapper(self.cb_client)
        wrapper.register(self.make_config())

        with mqtt_receiver(self.topic) as messages:
            wrapper.send("set_mode", "ON")
            payload = self.wait_for_payload(messages, lambda p: p == b"ON")

        self.assertEqual(payload, b"ON")

    def test_mqtt_custom_json_notification_is_received(self):
        """Verify a configurable JSON payload arrives through the broker."""
        config = self.make_config(
            payload_mode="custom_json",
            json_template={"device": "${id}", "mode": "${desiredMode}"},
        )
        wrapper = NotificationCommandWrapper(self.cb_client)
        wrapper.register(config)

        with mqtt_receiver(self.topic) as messages:
            wrapper.send("set_mode", "ON")
            payload = self.wait_for_payload(
                messages,
                lambda p: self._matches_json_payload(p),
            )

        self.assertEqual(
            json.loads(payload.decode("utf-8")),
            {"device": self.entity_id, "mode": "ON"},
        )

    def _matches_json_payload(self, raw):
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        return data == {"device": self.entity_id, "mode": "ON"}


if __name__ == "__main__":
    unittest.main()
