"""
This module contains NGSIv2 models for context subscription in the context
broker.
"""

from typing import Any, List, Dict, Union, Optional
from datetime import datetime
from aenum import Enum
from pydantic import (
    field_validator,
    model_validator,
    ConfigDict,
    BaseModel,
    conint,
    Field,
    Json,
)
from .base import AttrsFormat, EntityPattern, Http, Status, Expression
from filip.utils.validators import (
    validate_mqtt_url,
    validate_mqtt_topic,
    validate_kafka_url,
    validate_kafka_topic,
    validate_kafka_topic_template,
    KafkaSaslMechanism,
    KafkaSecurityProtocol,
)
from filip.models.ngsi_v2.context import ContextEntity
from filip.models.ngsi_v2.base import EntityPattern, Expression, DataType
from filip.custom_types import AnyMqttUrl, AnyKafkaUrl
import warnings

# The pydantic models still have a .json() function, but this method is deprecated.
# This affects the custom notification models, i.e. HttpCustom, MqttCustom and
# KafkaCustom, which all define a "json" field.
warnings.filterwarnings(
    "ignore",
    category=UserWarning,
    message=r'Field name "json" in "\w+" shadows an attribute in parent',
)


class NgsiPayloadAttr(BaseModel):
    """
    Model for NGSI V2 type payload in httpCustom/mqttCustom notifications.
    The difference between this model and the usual BaseValueAttribute model is that
    a metadata field is not allowed.
    In the absence of type/value in some attribute field, one should resort to partial
    representations ( as specified in the orion api manual), done by the BaseValueAttr.
    model.
    """

    model_config = ConfigDict(extra="forbid")
    type: Union[DataType, str] = Field(
        default=DataType.TEXT,
        description="The attribute type represents the NGSI value type of the "
        "attribute value. Note that FIWARE NGSI has its own type "
        "system for attribute values, so NGSI value types are not "
        "the same as JSON types. Allowed characters "
        "are the ones in the plain ASCII set, except the following "
        "ones: control characters, whitespace, &, ?, / and #.",
        max_length=256,
        min_length=1,
    )
    value: Optional[Any] = Field(
        default=None, title="Attribute value", description="the actual data"
    )


class NgsiPayload(BaseModel):
    """
    Model for NGSI V2 type payload in httpCustom/mqttCustom notifications.
    Differences between this model and the usual Context entity models include:
        - id and type are not mandatory
        - an attribute metadata field is not allowed
    """

    model_config = ConfigDict(extra="allow", validate_default=True)
    id: Optional[str] = Field(default=None, max_length=256, min_length=1, frozen=True)
    type: Optional[Union[str, Enum]] = Field(
        default=None,
        max_length=256,
        min_length=1,
        frozen=True,
    )

    @model_validator(mode="after")
    def validate_notification_attrs(self):
        for v in self.model_dump(exclude={"id", "type"}).values():
            assert isinstance(NgsiPayloadAttr.model_validate(v), NgsiPayloadAttr)
        return self


class Message(BaseModel):
    """
    Model for a notification message, when sent to other NGSIv2-APIs
    """

    subscriptionId: Optional[str] = Field(
        default=None,
        description="Id of the subscription the notification comes from",
    )
    data: List[ContextEntity] = Field(
        description="is an array with the notification data itself which "
        "includes the entity and all concerned attributes. Each "
        "element in the array corresponds to a different entity. "
        "By default, the entities are represented in normalized "
        "mode. However, using the attrsFormat modifier, a "
        "simplified representation mode can be requested."
    )


class HttpMethods(str, Enum):
    _init_ = "value __doc__"

    POST = "POST", "Post Method"
    PUT = "PUT", "Put Method"
    PATCH = "PATCH", "Patch Method"


class CustomNotificationBase(BaseModel):
    """
    Common base for the custom notification models (``HttpCustom``,
    ``MqttCustom`` and ``KafkaCustom``).

    It provides the fields for customizing the notification body, i.e.
    ``payload``, ``json`` and ``ngsi``, and makes sure that at most one of
    them is used at the same time, as required by the context broker.

    Note:
        Subclasses must re-declare the ``json`` field. The name shadows the
        deprecated ``BaseModel.json()`` method and pydantic < 2.12 would
        otherwise use that method as default value of the inherited field.
    https://fiware-orion.readthedocs.io/en/master/orion-api.html#custom-notifications
    """

    payload: Optional[str] = Field(
        default=None,
        description="the payload to be used in notifications. If omitted, the "
        'default payload (see "Notification Messages" sections) '
        "is used.",
    )
    json: Optional[Dict[str, Any]] = Field(
        default=None,
        description="get a json as notification. If omitted, the default"
        'payload (see "Notification Messages" sections) is used.',
    )
    ngsi: Optional[NgsiPayload] = Field(
        default=None,
        description="get an NGSI-v2 normalized entity as notification.If omitted, "
        'the default payload (see "Notification Messages" sections) is used.',
    )

    @model_validator(mode="after")
    def validate_notification_payloads(self):
        """
        Check that at most one of ``payload``, ``json`` and ``ngsi`` is set.

        Returns:
            validated model
        """
        filled_fields = [
            k
            for k, v in self.model_dump().items()
            if ((v is not None) and (k in ["payload", "ngsi", "json"]))
        ]
        if len(filled_fields) > 1:
            raise ValueError(
                "Only one of payload, json or ngsi fields accepted at the "
                f"same time in {type(self).__name__}, but got: "
                f"{', '.join(filled_fields)}."
            )
        return self


class HttpCustom(Http, CustomNotificationBase):
    """
    Model for custom notification patterns sent via HTTP
    """

    headers: Optional[Dict[str, Union[str, Json]]] = Field(
        default=None,
        description="a key-map of HTTP headers that are included in "
        "notification messages.",
    )
    qs: Optional[Dict[str, Union[str, Json]]] = Field(
        default=None,
        description="a key-map of URL query parameters that are included in "
        "notification messages.",
    )
    method: str = Field(
        default=HttpMethods.POST,
        description="the method to use when sending the notification "
        "(default is POST). Only valid HTTP methods are allowed. "
        "On specifying an invalid HTTP method, a 400 Bad Request "
        "error is returned.",
    )
    # ``json`` must be re-declared in every subclass of
    # ``CustomNotificationBase``. Otherwise, pydantic < 2.12 resolves the
    # inherited default to the deprecated ``BaseModel.json()`` method
    # instead of ``None``.
    # Additionally, ``HttpCustom`` keeps its previous, more restrictive type.
    json: Optional[Dict[str, Union[str, Json]]] = Field(
        default=None,
        description="get a json as notification. If omitted, the default"
        'payload (see "Notification Messages" sections) is used.',
    )
    timeout: Optional[int] = Field(
        default=None,
        description="Maximum time (in milliseconds) the subscription waits for the "
        "response. The maximum value allowed for this parameter is 1800000 "
        "(30 minutes). If timeout is defined to 0 or omitted, then the value "
        "passed as -httpTimeout CLI parameter is used. See section in the "
        "'Command line options' for more details.",
    )


class Mqtt(BaseModel):
    """
    Model for notifications sent via MQTT
    https://fiware-orion.readthedocs.io/en/3.8.0/user/mqtt_notifications/index.html
    """

    url: Union[AnyMqttUrl, str] = Field(
        description="to specify the MQTT broker endpoint to use. URL must "
        "start with mqtt:// and never contains a path (i.e. it "
        "only includes host and port)"
    )
    topic: str = Field(
        description="to specify the MQTT topic to use",
    )
    valid_type = field_validator("topic")(validate_mqtt_topic)
    qos: Optional[int] = Field(
        default=0,
        description="to specify the MQTT QoS value to use in the "
        "notifications associated to the subscription (0, 1 or 2). "
        "This is an optional field, if omitted then QoS 0 is used.",
        ge=0,
        le=2,
    )
    user: Optional[str] = Field(default=None, description="username if required")
    passwd: Optional[str] = Field(default=None, description="password if required")

    @field_validator("url", mode="before")
    @classmethod
    def coerce_url_to_str(cls, value):
        """
        Coerce URL-like objects (e.g. ``pydantic.AnyUrl`` instances) to plain
        strings before the ``Union[AnyMqttUrl, str]`` validation runs.
        Pydantic-core's URL validator only accepts native strings or ``Url``
        instances built with matching constraints, so passing e.g. an
        ``AnyUrl`` (built without the "mqtt" scheme constraint) raises a
        ValidationError even if its value is a valid mqtt:// URL.

        Args:
            value: url to coerce

        Returns:
            str or original value
        """
        if value is not None and not isinstance(value, str):
            value = str(value)
        return value

    @field_validator("url")
    @classmethod
    def check_url(cls, value):
        """
        Check if url has a valid structure
        Args:
            value: url to validate
        Returns:
            validated url
        """
        return validate_mqtt_url(url=value)


class MqttCustom(Mqtt, CustomNotificationBase):
    """
    Model for custom notification patterns sent via MQTT
    https://fiware-orion.readthedocs.io/en/3.8.0/user/mqtt_notifications/index.html
    """

    # ``json`` must be re-declared in every subclass of
    # ``CustomNotificationBase``. Otherwise, pydantic < 2.12 resolves the
    # inherited default to the deprecated ``BaseModel.json()`` method
    # instead of ``None``.
    json: Optional[Dict[str, Any]] = Field(
        default=None,
        description="get a json as notification. If omitted, the default"
        'payload (see "Notification Messages" sections) is used.',
    )


class Kafka(BaseModel):
    """
    Model for notifications sent via Kafka
    https://fiware-orion.readthedocs.io/en/master/user/kafka_notifications.html
    """

    url: Union[AnyKafkaUrl, str] = Field(
        description="to specify the Kafka broker endpoint to use. URL must "
        "start with kafka:// and never contains a path (i.e. it "
        "only includes host and port). To address a whole cluster, the "
        "endpoints of multiple brokers can be given as a comma separated "
        "list, e.g. kafka://broker1:9092,broker2:9092"
    )
    topic: str = Field(
        description="to specify the Kafka topic to use",
        min_length=1,
        max_length=249,
    )
    valid_topic = field_validator("topic")(validate_kafka_topic)
    key: Optional[str] = Field(
        default=None,
        description="to specify the Kafka message key to use. If omitted or "
        "set to null, the notification is sent with a null key and the "
        "destination partition is assigned automatically according to the "
        "producer configuration.",
    )
    user: Optional[str] = Field(
        default=None,
        description="user name used for Kafka SASL authentication. Must be "
        "used together with passwd.",
    )
    passwd: Optional[str] = Field(
        default=None,
        description="passphrase used for Kafka SASL authentication. Must be "
        "used together with user. It is always obfuscated when retrieving "
        "subscription information.",
    )
    saslMechanism: Optional[KafkaSaslMechanism] = Field(
        default=None,
        description="SASL mechanism to use when authentication is enabled. "
        "Mandatory if user and passwd are set.",
    )
    securityProtocol: Optional[KafkaSecurityProtocol] = Field(
        default=None,
        description="Kafka security protocol to use when authentication is "
        "enabled. If omitted, SASL_SSL is used by default when "
        "authentication is enabled, i.e. when user and passwd are set.",
    )

    @field_validator("url")
    @classmethod
    def check_url(cls, value):
        """
        Check if url has a valid structure
        Args:
            value: url to validate
        Returns:
            validated url
        """
        return validate_kafka_url(url=value)

    @model_validator(mode="after")
    def validate_authentication(self):
        """
        Check that the fields required for SASL authentication are consistent

        Returns:
            validated model
        """
        if bool(self.user) != bool(self.passwd):
            raise ValueError(
                "'user' and 'passwd' must be used together in kafka notifications."
            )
        if self.user and self.saslMechanism is None:
            raise ValueError(
                "'saslMechanism' is mandatory if 'user' and 'passwd' are set."
            )
        return self


class KafkaCustom(Kafka, CustomNotificationBase):
    """
    Model for custom notification patterns sent via Kafka
    https://fiware-orion.readthedocs.io/en/master/user/kafka_notifications.html
    """

    topic: str = Field(
        description="to specify the Kafka topic to use. Macro replacement is "
        "also performed for this field, i.e. a topic based on an attribute. "
        "Therefore the maximum topic length of 249 characters can only be "
        "checked by the context broker at notification time.",
        min_length=1,
    )
    valid_topic = field_validator("topic")(validate_kafka_topic_template)
    key: Optional[str] = Field(
        default=None,
        description="to specify the Kafka message key to use. Macro "
        "replacement is also performed for this field. If omitted or set to "
        "null, the notification is sent with a null key.",
    )
    headers: Optional[Dict[str, Union[str, Json]]] = Field(
        default=None,
        description="a key-map of headers that are included in notification "
        "messages. Next to the headers that Orion sends by default, i.e. "
        "Fiware-Service, Fiware-ServicePath, Fiware-Correlator and "
        "Ngsiv2-AttrsFormat, custom headers can be defined here. Note that "
        "attempts to overwrite Fiware-Correlator and Ngsiv2-AttrsFormat are "
        "ignored by the context broker.",
    )
    # ``json`` must be re-declared in every subclass of
    # ``CustomNotificationBase``. Otherwise, pydantic < 2.12 resolves the
    # inherited default to the deprecated ``BaseModel.json()`` method
    # instead of ``None``.
    json: Optional[Dict[str, Any]] = Field(
        default=None,
        description="get a json as notification. If omitted, the default"
        'payload (see "Notification Messages" sections) is used.',
    )


class Notification(BaseModel):
    """
    If the notification attributes are left empty, all attributes will be
    included in the notifications. Otherwise, only the specified ones will
    be included.
    """

    model_config = ConfigDict(validate_assignment=True)
    timesSent: Optional[Any] = Field(
        default=None,
        description="Not editable, only present in GET operations. "
        "Number of notifications sent due to this subscription.",
    )
    http: Optional[Http] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the HTTP protocol. Cannot be used "
        'together with "httpCustom, mqtt, mqttCustom, kafka, kafkaCustom"',
    )
    httpCustom: Optional[HttpCustom] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the HTTP protocol. Cannot be used "
        'together with "http, mqtt, mqttCustom, kafka, kafkaCustom"',
    )
    mqtt: Optional[Mqtt] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the MQTT protocol. Cannot be used "
        'together with "http, httpCustom, mqttCustom, kafka, kafkaCustom"',
    )
    mqttCustom: Optional[MqttCustom] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the MQTT protocol. Cannot be used "
        'together with "http, httpCustom, mqtt, kafka, kafkaCustom"',
    )
    kafka: Optional[Kafka] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the Kafka protocol. Cannot be used "
        'together with "http, httpCustom, mqtt, mqttCustom, kafkaCustom"',
    )
    kafkaCustom: Optional[KafkaCustom] = Field(
        default=None,
        description="It is used to convey parameters for notifications "
        "delivered through the Kafka protocol. Cannot be used "
        'together with "http, httpCustom, mqtt, mqttCustom, kafka"',
    )
    attrs: Optional[List[str]] = Field(
        default=None,
        description="List of attributes to be included in notification "
        "messages. It also defines the order in which attributes "
        "must appear in notifications when attrsFormat value is "
        'used (see "Notification Messages" section). An empty list '
        "means that all attributes are to be included in "
        'notifications. See "Filtering out attributes and '
        'metadata" section for more detail.',
    )
    exceptAttrs: Optional[List[str]] = Field(
        default=None,
        description="List of attributes to be excluded from the notification "
        "message, i.e. a notification message includes all entity "
        "attributes except the ones listed in this field.",
    )
    attrsFormat: Optional[AttrsFormat] = Field(
        default=AttrsFormat.NORMALIZED,
        description="specifies how the entities are represented in "
        "notifications. Accepted values are normalized (default), "
        "keyValues or values. If attrsFormat takes any value "
        "different than those, an error is raised. See detail in "
        '"Notification Messages" section.',
    )
    metadata: Optional[Any] = Field(
        default=None,
        description="List of metadata to be included in notification messages. "
        'See "Filtering out attributes and metadata" section in https://fiware-orion.readthedocs.io/en/master/orion-api.html#filtering-out-attributes-and-metadata for '
        "more detail.",
    )
    onlyChangedAttrs: Optional[bool] = Field(
        default=False,
        description="Only supported by Orion Context Broker!"
        "If set to true then notifications associated to the "
        "subscription include only attributes that changed in the "
        "triggering update request, in combination with the attrs "
        "or exceptAttrs field. For instance, if attrs is "
        "[A=1, B=2, C=3] and A=0 is updated. In case "
        "onlyChangedAttrs=false, CB notifies [A=0, B=2, C=3]."
        "In case onlyChangedAttrs=true, CB notifies "
        "[A=0, B=null, C=null]. This ",
    )
    lastSuccess: Optional[Any] = Field(
        default=None,
        description="Not editable, only present in GET operations. "
        "A Timestamp in ISO8601 format for last successful "
        "notification. Not present if subscription has never "
        "had a successful notification.",
    )
    lastSuccessCode: Optional[Any] = Field(
        default=None,
        description="Not editable, only present in GET operations. "
        "HTTP status code of the last successful notification.",
    )
    lastFailure: Optional[Any] = Field(
        default=None,
        description="Not editable, only present in GET operations"
        "Last failure timestamp in ISO8601 format. Not present if "
        "subscription has never had a problem with notifications.",
    )
    lastFailureReason: Optional[Any] = Field(
        default=None,
        description="Not editable, only present in GET operations. "
        "A string with the reason for the last failure. ",
    )
    covered: Optional[bool] = Field(
        default=False,
        description="A flag to decide whether to include not existing attribute in "
        "notifications. It can be useful for those notification endpoints "
        "that are not flexible enough for a variable set of attributes and "
        "needs always the same set of incoming attributes in every received"
        " notification "
        "https://fiware-orion.readthedocs.io/en/master/orion-api.html#covered-subscriptions",
    )

    @model_validator(mode="after")
    def validate_attr(self):
        if self.exceptAttrs is not None:
            assert self.attrs is None
        return self

    @model_validator(mode="after")
    def validate_endpoints(self):
        """
        Check that the notification is delivered via a single endpoint, i.e.
        that at most one of the transport protocol specific fields is used

        Returns:
            validated model
        """
        used_endpoints = [
            endpoint
            for endpoint in (
                "http",
                "httpCustom",
                "mqtt",
                "mqttCustom",
                "kafka",
                "kafkaCustom",
            )
            if getattr(self, endpoint) is not None
        ]
        if len(used_endpoints) > 1:
            raise ValueError(
                f"Only one notification endpoint is allowed, but the "
                f"following are used at the same time: "
                f"{', '.join(used_endpoints)}"
            )
        return self

    @model_validator(mode="after")
    def validate_covered_attrs(self):
        if self.covered is True:
            if isinstance(self.attrs, list) and len(self.attrs) > 0:
                return self
            else:
                raise ValueError("Covered notification need an explicit list of attrs.")
        return self


class Response(Notification):
    """
    Server response model for notifications
    """

    timesSent: int = Field(
        description="(not editable, only present in GET operations): "
        "Number of notifications sent due to this subscription."
    )
    lastNotification: datetime = Field(
        description="(not editable, only present in GET operations): "
        "Last notification timestamp in ISO8601 format."
    )
    lastFailure: Optional[datetime] = Field(
        default=None,
        description="(not editable, only present in GET operations): "
        "Last failure timestamp in ISO8601 format. Not present if "
        "subscription has never had a problem with notifications.",
    )
    lastSuccess: Optional[datetime] = Field(
        default=None,
        description="(not editable, only present in GET operations): "
        "Timestamp in ISO8601 format for last successful "
        "notification. Not present if subscription has never "
        "had a successful notification.",
    )


class Condition(BaseModel):
    """
    Notification rules are as follow:
    If attrs and expression are used, a notification is sent whenever one of
    the attributes in the attrs list changes and at the same time expression
    matches.
    If attrs is used and expression is not used, a notification is sent
    whenever any of the attributes in the attrs list changes.
    If attrs is not used and expression is used, a notification is sent
    whenever any of the attributes of the entity changes and at the same time
    expression matches.
    If neither attrs nor expression are used, a notification is sent whenever
    any of the attributes of the entity changes.
    alterationTypes: for more information about this field, see
    https://github.com/telefonicaid/fiware-orion/blob/3.8.0/doc/manuals/orion-api.md#subscriptions-based-in-alteration-type

    """

    attrs: Optional[Union[str, List[str]]] = Field(
        default=None, description="array of attribute names"
    )
    expression: Optional[Union[str, Expression]] = Field(
        default=None,
        description="an expression composed of q, mq, georel, geometry and "
        'coords (see "List entities" operation above about this '
        "field).",
    )
    alterationTypes: Optional[List[str]] = Field(
        default=None, description="list of alteration types triggering the subscription"
    )

    @field_validator("attrs")
    def check_attrs(cls, v):
        if isinstance(v, list):
            return v
        elif isinstance(v, str):
            return [v]
        else:
            raise TypeError()

    @field_validator("alterationTypes")
    def check_alteration_types(cls, v):
        allowed_types = {"entityCreate", "entityDelete", "entityUpdate", "entityChange"}

        if v is None:
            return None
        elif isinstance(v, list):
            for item in v:
                if item not in allowed_types:
                    raise ValueError(
                        f"{item} is not a valid alterationType"
                        f" allowed values are {allowed_types}"
                    )
            return v
        else:
            raise ValueError("alterationTypes must be a list of strings")


class Subject(BaseModel):
    """
    Model for subscription subject
    """

    entities: List[EntityPattern] = Field(
        description="A list of objects, each one composed of by an Entity " "Object:"
    )
    condition: Optional[Condition] = Field(
        default=None,
    )


class Subscription(BaseModel):
    """
    Subscription payload validations
    https://fiware-orion.readthedocs.io/en/master/user/ngsiv2_implementation_notes/index.html#subscription-payload-validations
    """

    model_config = ConfigDict(validate_assignment=True)

    id: Optional[str] = Field(
        default=None,
        description="Subscription unique identifier. Automatically created at "
        "creation time.",
    )
    description: Optional[str] = Field(
        default=None,
        description="A free text used by the client to describe the " "subscription.",
    )
    status: Optional[Status] = Field(
        default=Status.ACTIVE,
        description="Either active (for active subscriptions) or inactive "
        "(for inactive subscriptions). If this field is not "
        "provided at subscription creation time, new subscriptions "
        "are created with the active status, which can be changed"
        " by clients afterwards. For expired subscriptions, this "
        "attribute is set to expired (no matter if the client "
        "updates it to active/inactive). Also, for subscriptions "
        "experiencing problems with notifications, the status is "
        "set to failed. As soon as the notifications start working "
        "again, the status is changed back to active.",
    )
    subject: Subject = Field(
        description="An object that describes the subject of the subscription.",
        json_schema_extra={
            "example": {
                "entities": [{"idPattern": ".*", "type": "Room"}],
                "condition": {
                    "attrs": ["temperature"],
                    "expression": {"q": "temperature>40"},
                },
            }
        },
    )
    notification: Notification = Field(
        description="An object that describes the notification to send when "
        "the subscription is triggered.",
        json_schema_extra={
            "example": {
                "http": {"url": "http://localhost:1234"},
                "attrs": ["temperature", "humidity"],
            }
        },
    )
    expires: Optional[datetime] = Field(
        default=None,
        description="Subscription expiration date in ISO8601 format. "
        "Permanent subscriptions must omit this field.",
    )

    throttling: Optional[
        conint(
            strict=True,
            ge=0,
        )
    ] = Field(
        default=None,
        strict=True,
        description="Minimal period of time in seconds which "
        "must elapse between two consecutive notifications. "
        "It is optional.",
    )
