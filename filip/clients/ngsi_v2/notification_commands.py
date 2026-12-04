"""Notification-based MQTT command wrapper."""

from __future__ import annotations

from typing import Any, Optional

from filip.clients.ngsi_v2.cb import ContextBrokerClient
from filip.models.ngsi_v2.context import ContextAttribute
from filip.models.ngsi_v2.notification_commands import NotificationCommandConfig
from filip.models.ngsi_v2.subscriptions import Notification, Subscription


class NotificationCommandWrapper:
    """Register MQTT command subscriptions and trigger them using NGSIv2.

    Entity and its command attribute must already exist in Orion. The wrapper
    does not create, provision, or modify IoT-Agent devices.
    """

    def __init__(self, cb_client: ContextBrokerClient) -> None:
        self.cb_client = cb_client
        self._commands: dict[str, tuple[NotificationCommandConfig, str]] = {}

    @staticmethod
    def build_subscription(config: NotificationCommandConfig) -> Subscription:
        """Build a validated FiLiP Subscription without network calls."""
        mqtt_options: dict[str, Any] = {
            "url": config.endpoint,
            "topic": config.resolved_topic(),
            "qos": config.qos,
        }
        if config.mqtt_user is not None:
            mqtt_options["user"] = config.mqtt_user
        if config.mqtt_password is not None:
            mqtt_options["passwd"] = config.mqtt_password

        if config.payload_mode == "ngsi":
            notification = Notification(
                mqtt=mqtt_options,
                attrs=[config.attribute],
            )
        else:
            if config.payload_mode == "legacy_json":
                mqtt_options["json"] = {config.name: f"${{{config.attribute}}}"}
            elif config.payload_mode == "value":
                mqtt_options["payload"] = f"${{{config.attribute}}}"
            elif config.payload_mode == "custom_text":
                mqtt_options["payload"] = config.payload_template
            elif config.payload_mode == "custom_json":
                mqtt_options["json"] = config.json_template

            notification = Notification(
                mqttCustom=mqtt_options,
                attrs=[config.attribute],
            )

        return Subscription(
            description=(
                f"FiLiP notification command {config.name} "
                f"for entity {config.entity_id}"
            ),
            subject={
                "entities": [
                    {
                        "id": config.entity_id,
                        "type": config.entity_type,
                    }
                ],
                "condition": {"attrs": [config.attribute]},
            },
            notification=notification,
            throttling=config.throttling,
        )

    def register(self, config: NotificationCommandConfig) -> str:
        """Register with Orion; return subscription ID.

        FiLiP can return the ID of an existing identical subscription. Calling
        this method does not necessarily mean this wrapper owns that remote ID.
        """
        if config.name in self._commands:
            raise ValueError(f"Command {config.name!r} is already registered")

        subscription = self.build_subscription(config)
        subscription_id = self.cb_client.post_subscription(subscription)
        # Only store registration after a successful network operation.
        self._commands[config.name] = (config.model_copy(deep=True), subscription_id)
        return subscription_id

    @staticmethod
    def _subscription_mismatch(
        existing: Subscription,
        expected: Subscription,
    ) -> Optional[str]:
        """Return why an Orion subscription is incompatible, or None.

        Only command-relevant properties are compared; descriptions and
        server-owned delivery statistics are intentionally ignored. MQTT
        passwords cannot be verified because Orion masks them in GET results.
        """
        status = getattr(existing.status, "value", existing.status)
        if status is not None and status != "active":
            return f"subscription is not active (status={status})"

        if len(existing.subject.entities) != 1:
            return "entity selection differs"

        actual_entity = existing.subject.entities[0]
        expected_entity = expected.subject.entities[0]
        if (
            actual_entity.id != expected_entity.id
            or actual_entity.type != expected_entity.type
            or actual_entity.idPattern is not None
            or actual_entity.typePattern is not None
        ):
            return "entity ID or type differs"

        condition = existing.subject.condition
        if condition is None or condition.attrs != expected.subject.condition.attrs:
            return "trigger attributes differ"

        # Extra filters can suppress a command notification even when the
        # attribute matches, so do not silently attach to such subscriptions.
        if condition.alterationTypes:
            return "subscription has extra alteration type restrictions"
        if condition.expression is not None:
            expr = condition.expression
            if isinstance(expr, str):
                has_filter = bool(expr.strip())
            else:
                has_filter = any(
                    str(value).strip()
                    for value in expr.model_dump(exclude_none=True).values()
                )
            if has_filter:
                return "subscription has extra query/geo filters"

        if existing.notification.attrs != expected.notification.attrs:
            return "notification attributes differ"

        if (existing.throttling or 0) != (expected.throttling or 0):
            return "throttling differs"

        mode = "mqtt" if expected.notification.mqtt is not None else "mqttCustom"
        actual_mqtt = getattr(existing.notification, mode)
        expected_mqtt = getattr(expected.notification, mode)
        other_mode = "mqttCustom" if mode == "mqtt" else "mqtt"
        if (
            actual_mqtt is None
            or getattr(existing.notification, other_mode) is not None
        ):
            return "MQTT notification mode differs"

        if str(actual_mqtt.url).rstrip("/") != str(expected_mqtt.url).rstrip("/"):
            return "MQTT endpoint differs"
        if actual_mqtt.topic != expected_mqtt.topic:
            return "MQTT topic differs"
        if (actual_mqtt.qos or 0) != (expected_mqtt.qos or 0):
            return "MQTT QoS differs"
        if actual_mqtt.user != expected_mqtt.user:
            return "MQTT username differs"

        if mode == "mqttCustom":
            if actual_mqtt.payload != expected_mqtt.payload:
                return "MQTT payload template differs"
            if actual_mqtt.json != expected_mqtt.json:
                return "MQTT JSON template differs"
            if actual_mqtt.ngsi != expected_mqtt.ngsi:
                return "MQTT NGSI template differs"

        return None

    def attach(
        self,
        config: NotificationCommandConfig,
        subscription_id: Optional[str] = None,
    ) -> str:
        """Reuse a remote Orion subscription without registering a new one.

        If ``subscription_id`` is supplied, read and validate that subscription.
        Otherwise, find an *exactly matching* command subscription using
        ``get_subscription_list()``. Ambiguous or absent matches fail closed.
        After attaching, ``send()`` works just as it does after ``register()``.

        Matching does not validate MQTT passwords, which Orion masks on GET.
        Always use the ContextBrokerClient configured for the correct tenant.
        """
        if config.name in self._commands:
            raise ValueError(f"Command {config.name!r} is already registered")

        expected = self.build_subscription(config)

        if subscription_id is not None:
            if not subscription_id.strip():
                raise ValueError("subscription_id cannot be empty")
            existing = self.cb_client.get_subscription(subscription_id)
            if existing.id is not None and existing.id != subscription_id:
                raise ValueError("Orion returned a different subscription ID")
            reason = self._subscription_mismatch(existing, expected)
            if reason is not None:
                raise ValueError(
                    f"Cannot attach command {config.name!r} to "
                    f"subscription {subscription_id!r}: {reason}"
                )
            attached_id = subscription_id
        else:
            matches = [
                sub
                for sub in self.cb_client.get_subscription_list()
                if sub.id is not None
                and self._subscription_mismatch(sub, expected) is None
            ]
            if not matches:
                raise LookupError(
                    f"No matching Orion subscription found for {config.name!r}"
                )
            if len(matches) > 1:
                raise ValueError(
                    f"Found {len(matches)} matching subscriptions for "
                    f"{config.name!r}; specify subscription_id explicitly"
                )
            attached_id = matches[0].id

        # No POST/PATCH/DELETE: attach only restores the local mapping.
        self._commands[config.name] = (config.model_copy(deep=True), attached_id)
        return attached_id

    def send(self, name: str, value: Any) -> None:
        """Update an existing NGSIv2 attribute to trigger a command.

        Successful return means the Context Broker accepted the update,
        NOT that the device has received or executed the command.
        """
        if name not in self._commands:
            raise KeyError(f"Command {name!r} is not registered")
        config, _ = self._commands[name]
        self.cb_client.update_existing_entity_attributes(
            entity_id=config.entity_id,
            entity_type=config.entity_type,
            attrs={
                config.attribute: ContextAttribute(
                    type=config.attribute_type,
                    value=value,
                )
            },
            forcedUpdate=config.forced_update,
        )

    def unregister(self, name: str, *, delete_remote: bool = False) -> None:
        """Forget locally, optionally delete the remote Orion subscription.

        Remote deletion is opt-in because FiLiP may have returned an existing
        subscription created or shared by another application.
        """
        if name not in self._commands:
            raise KeyError(f"Command {name!r} is not registered")
        _, subscription_id = self._commands[name]
        if delete_remote:
            self.cb_client.delete_subscription(subscription_id)
        del self._commands[name]

    def get_subscription_id(self, name: str) -> str:
        """Return the subscription ID registered for this command."""
        if name not in self._commands:
            raise KeyError(f"Command {name!r} is not registered")
        return self._commands[name][1]
