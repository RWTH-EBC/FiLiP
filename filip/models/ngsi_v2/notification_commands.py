"""Configuration of notification-based MQTT commands."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


PayloadMode = Literal["legacy_json", "value", "custom_text", "custom_json", "ngsi"]


class NotificationCommandConfig(BaseModel):
    """Describe how an NGSIv2 attribute update becomes an MQTT notification.

    ``legacy_json`` uses the outgoing IoT-Agent JSON command shape by default:
    topic ``/<api_key>/<device_id>/cmd`` and JSON ``{name: attribute_value}``.
    It does *not* recreate automatic legacy command acknowledgements.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="Public command name")
    entity_id: str = Field(min_length=1)
    entity_type: str = Field(min_length=1)
    attribute: str = Field(
        min_length=1, description="Existing NGSIv2 actuator attribute"
    )
    attribute_type: str = Field(default="Text", min_length=1)

    endpoint: str = Field(description="MQTT broker URL reachable from Orion")
    topic: str | None = None
    api_key: str | None = None
    device_id: str | None = None

    payload_mode: PayloadMode = "legacy_json"
    payload_template: str | None = None
    json_template: dict[str, Any] | None = None

    qos: int = Field(default=1, ge=0, le=2)
    throttling: int = Field(default=0, ge=0)
    forced_update: bool = True
    mqtt_user: str | None = None
    mqtt_password: str | None = Field(default=None, repr=False)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, endpoint: str) -> str:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "mqtt"
            or not parsed.hostname
            or parsed.path not in ("",)
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError(
                "endpoint must be mqtt://hostname[:port] without path, "
                "query or embedded credentials"
            )
        return endpoint

    @model_validator(mode="after")
    def validate_payload_and_topic(self):
        if self.topic is None and not (self.api_key and self.device_id):
            raise ValueError("Set topic or provide both api_key and device_id")

        if self.payload_mode == "custom_text":
            if self.payload_template is None:
                raise ValueError("custom_text requires payload_template")
        elif self.payload_template is not None:
            raise ValueError("payload_template is only valid for custom_text")

        if self.payload_mode == "custom_json":
            if self.json_template is None:
                raise ValueError("custom_json requires json_template")
        elif self.json_template is not None:
            raise ValueError("json_template is only valid for custom_json")

        return self

    def resolved_topic(self) -> str:
        """Return the configured topic or the legacy IoT-Agent JSON topic."""
        if self.topic is not None:
            return self.topic
        return f"/{self.api_key}/{self.device_id}/cmd"
