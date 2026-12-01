"""e14 - Notification-based commands using NotificationCommandWrapper.

This example reimplements the two actuators from
``e14_ngsi_v2_notification_based_command.py`` using the new FiLiP wrapper.

What you will learn
-------------------
1. Create two ordinary Orion entities (NO IoT-Agent DeviceCommand).
2. Configure two commands with different MQTT payload formats:
   * Actuator 1: a normal NGSI-v2 JSON notification (``payload_mode='ngsi'``).
   * Actuator 2: just the attribute value (``payload_mode='value'``).
3. Register subscriptions once using ``wrapper.register(config)``.
4. Reuse existing subscriptions after restarting Python with ``wrapper.attach(config)``.
5. Send commands using ``wrapper.send(name, value)``.
6. Receive the MQTT notifications in an example actuator (Paho MQTT).

"""

import argparse
import json
import logging
import os
import queue
import time
from threading import Event
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt

from filip.clients.ngsi_v2 import ContextBrokerClient
from filip.clients.ngsi_v2.notification_commands import NotificationCommandWrapper
from filip.config import settings
from filip.models import FiwareHeader
from filip.models.ngsi_v2.context import ContextEntity
from filip.models.ngsi_v2.notification_commands import NotificationCommandConfig


LOGGER = logging.getLogger(__name__)

# Keep the same two examples as e14. Use separate demo entities to avoid
# colliding with existing entities created by other examples.
ACTUATOR_1_ID = "e14_wrapper_actuator_1"
ACTUATOR_2_ID = "e14_wrapper_actuator_2"
ENTITY_TYPE = "Actuator"
NORMAL_TOPIC = "actuator/e14/1"
CUSTOM_TOPIC = "actuator/e14/2"


def _default_notification_endpoint():
    """Use Orion's internal MQTT URL if configured, otherwise the public one."""
    url = getattr(settings, "MQTT_BROKER_URL_INTERNAL", None)
    if url is None:
        url = settings.MQTT_BROKER_URL
    return str(url).rstrip("/")


def _default_listener_url():
    """The MQTT address that this Python example can connect to."""
    return str(settings.MQTT_BROKER_URL).rstrip("/")


class ExampleMqttActuator:
    """Receive two MQTT topics and show their different message formats."""

    def __init__(self, broker_url):
        parsed = urlsplit(broker_url)
        if parsed.scheme != "mqtt" or not parsed.hostname:
            raise ValueError("MQTT listener URL must look like mqtt://host:1883")
        self.host = parsed.hostname
        self.port = parsed.port or 1883
        self.ready = Event()
        self.received = queue.Queue()
        self._subscriptions_confirmed = 0

        self.client = mqtt.Client(
            userdata=None,
            protocol=mqtt.MQTTv5,
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            transport="tcp",
        )
        self.client.on_connect = self._on_connect
        self.client.on_subscribe = self._on_subscribe
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code != 0:
            LOGGER.error("MQTT connection failed: %s", reason_code)
            return
        LOGGER.info("MQTT listener connected")
        self._subscriptions_confirmed = 0
        client.subscribe(NORMAL_TOPIC, qos=1)
        client.subscribe(CUSTOM_TOPIC, qos=1)

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties=None):
        self._subscriptions_confirmed += 1
        if self._subscriptions_confirmed >= 2:
            self.ready.set()

    def _on_message(self, client, userdata, msg):
        self.received.put((msg.topic, msg.payload))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        LOGGER.info("MQTT listener disconnected: %s", reason_code)

    def start(self):
        self.client.connect(host=self.host, port=self.port, keepalive=60)
        self.client.loop_start()
        if not self.ready.wait(timeout=10):
            self.stop()
            raise TimeoutError("MQTT subscriptions were not acknowledged")
        print("MQTT listener subscribed to:", NORMAL_TOPIC, "and", CUSTOM_TOPIC)

    def stop(self):
        self.client.disconnect()
        self.client.loop_stop()

    def drain_old_messages(self):
        """Ignore initial or leftover notifications when testing a command."""
        while True:
            try:
                self.received.get_nowait()
            except queue.Empty:
                break

    def wait_for(self, expected_topic, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                topic, payload = self.received.get(
                    timeout=min(1, max(0.01, deadline - time.monotonic()))
                )
            except queue.Empty:
                continue
            if topic == expected_topic:
                return payload
            LOGGER.info("Received message on other topic: %s", topic)
        raise TimeoutError("No MQTT notification received on " + expected_topic)


def make_command_configs(endpoint):
    """Map the two e14 actuator examples to the new wrapper configuration."""
    toggle = NotificationCommandConfig(
        name="set_toggle",  # Public command name passed to wrapper.send()
        entity_id=ACTUATOR_1_ID,  # Orion entity that already has the attribute
        entity_type=ENTITY_TYPE,
        attribute="toggle",  # Attribute monitored by the subscription
        attribute_type="Boolean",
        endpoint=endpoint,  # MQTT address reachable FROM ORION
        topic=NORMAL_TOPIC,  # Freely configurable downlink topic
        payload_mode="ngsi",  # Normal verbose NGSI-v2 JSON notification
        qos=1,
        forced_update=True,
    )
    heat_power = NotificationCommandConfig(
        name="set_heat_power",
        entity_id=ACTUATOR_2_ID,
        entity_type=ENTITY_TYPE,
        attribute="heatPower",
        attribute_type="Number",
        endpoint=endpoint,
        topic=CUSTOM_TOPIC,
        payload_mode="value",  # mqttCustom with ${heatPower}, e.g. "500"
        qos=1,
        forced_update=True,
    )
    return toggle, heat_power


def create_entities_if_missing(cb_client):
    """Create the ordinary NGSI-v2 entities; leave existing ones unchanged."""
    entities = (
        ContextEntity(
            id=ACTUATOR_1_ID,
            type=ENTITY_TYPE,
            toggle={"type": "Boolean", "value": False},
        ),
        ContextEntity(
            id=ACTUATOR_2_ID,
            type=ENTITY_TYPE,
            heatPower={"type": "Number", "value": 0},
        ),
    )
    for entity in entities:
        if cb_client.does_entity_exist(entity_id=entity.id, entity_type=entity.type):
            print("Using existing Orion entity:", entity.id)
        else:
            cb_client.post_entity(entity)
            print("Created Orion entity:", entity.id)


def prepare_commands(wrapper, configs, mode):
    """Register once or attach to unchanged subscriptions after a restart."""
    for config in configs:
        if mode == "register":
            subscription_id = wrapper.register(config)
            print("Registered command", config.name, "->", subscription_id)
        else:
            # This performs only GET calls against Orion subscriptions.
            # No subscription POST, PATCH or DELETE occurs.
            subscription_id = wrapper.attach(config)
            print("Attached existing command", config.name, "->", subscription_id)


def send_and_show(wrapper, listener, name, value, topic):
    """Update Orion through the wrapper, then display MQTT actuator output."""
    listener.drain_old_messages()
    print("\nSending", name, "=", value)
    wrapper.send(name, value)

    try:
        payload = listener.wait_for(topic, timeout=10)
    except TimeoutError as error:
        print("WARNING:", error)
        print("Orion accepted the update, but MQTT delivery is not confirmed.")
        return

    if topic == NORMAL_TOPIC:
        data = json.loads(payload.decode("utf-8"))
        print("Actuator 1 received NGSI-v2 JSON:")
        print(json.dumps(data, indent=2))
        actual = data["data"][0]["toggle"]["value"]
        print("Turn toggle to:", actual)
    else:
        actual = payload.decode("utf-8")
        print("Actuator 2 received custom payload:", actual)
        print("Set heat power to:", actual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("register", "attach"),
        default="register",
        help="Register once, then use attach on later runs (default: register)",
    )
    parser.add_argument(
        "--service",
        default=os.environ.get("FIWARE_EXAMPLE_SERVICE", "filip"),
        help="FIWARE service (default: filip)",
    )
    parser.add_argument(
        "--service-path",
        default=os.environ.get("FIWARE_EXAMPLE_SERVICEPATH", "/"),
        help="FIWARE service path (default: /)",
    )
    parser.add_argument(
        "--endpoint",
        default=os.environ.get(
            "FIWARE_MQTT_NOTIFICATION_ENDPOINT", _default_notification_endpoint()
        ),
        help="MQTT broker URL reachable FROM ORION (default: configured internal URL)",
    )
    parser.add_argument(
        "--listener-url",
        default=os.environ.get("FIWARE_MQTT_LISTENER_URL", _default_listener_url()),
        help="MQTT broker URL reachable from this Python process",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    header = FiwareHeader(service=args.service, service_path=args.service_path)
    cb_client = ContextBrokerClient(url=settings.CB_URL, fiware_header=header)
    wrapper = NotificationCommandWrapper(cb_client)

    configs = make_command_configs(args.endpoint)
    listener = ExampleMqttActuator(args.listener_url)

    try:
        if args.mode == "register":
            create_entities_if_missing(cb_client)
        else:
            # A missing entity should fail early rather than silently recreating
            # something in a run intended to reuse existing setup.
            for config in configs:
                if not cb_client.does_entity_exist(
                    entity_id=config.entity_id,
                    entity_type=config.entity_type,
                ):
                    raise RuntimeError(
                        "Entity is missing: "
                        + config.entity_id
                        + "; run --mode register first"
                    )

        listener.start()  # Subscribe before triggering a command.
        prepare_commands(wrapper, configs, args.mode)
        send_and_show(wrapper, listener, "set_toggle", True, NORMAL_TOPIC)
        send_and_show(wrapper, listener, "set_toggle", False, NORMAL_TOPIC)
        send_and_show(wrapper, listener, "set_heat_power", 500, CUSTOM_TOPIC)
        send_and_show(wrapper, listener, "set_heat_power", 1000, CUSTOM_TOPIC)

        print("\nFinished. Subscriptions remain stored in Orion.")
        print("Run again with --mode attach to reuse them.")
    finally:
        listener.stop()
        cb_client.close()


if __name__ == "__main__":
    main()
