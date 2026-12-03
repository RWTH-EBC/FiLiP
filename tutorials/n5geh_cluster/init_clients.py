"""
Example e13: Obtain FIWARE tokens via python-keycloak and refresh them per request.
The FiwareHeaderSecureKeycloak class uses a KeycloakTokenManager to fetch and cache tokens, refreshing them before they
expire so every outgoing request receives a fresh Authorization header.
"""

import json
import os
import time
from pathlib import Path

from typing import Any, Callable, Optional
from urllib.parse import urlparse

import paho.mqtt.client as mqtt
import requests
import urllib3
from filip.clients.ngsi_v2 import ContextBrokerClient, IoTAClient, QuantumLeapClient
from filip.config import settings
from filip.models.base import KeycloakTokenManager, FiwareHeaderSecureDynamic

urllib3.disable_warnings()
CB_URL = "https://n5geh.eonerc.rwth-aachen.de/orion/"
IOTA_URL = "https://n5geh.eonerc.rwth-aachen.de/iota/"
QL_URL = "https://n5geh.eonerc.rwth-aachen.de/ql/"
QL_URL_INTERNAL = "http://quantumleap-quantumleap.timeseries.svc.cluster.local:8668"
# MQTT settings
MQTT_BROKER_URL = "mqtt://mqtt.n5geh.eonerc.rwth-aachen.de:8883"
MQTT_INTERNAL_URL = "mqtt://emqx-listeners.emqx.svc.cluster.local:1883"

# FIWARE-Service
SERVICE = "ebcdev1"
# FIWARE-Servicepath
SERVICE_PATH = "/"
KEYCLOAK_HOST = "https://sso.eonerc.rwth-aachen.de"
KEYCLOAK_REALM = "EBC-Dev"


# Resolve credential.json relative to this file, so the scripts work no matter
# from which working directory they are executed
CREDENTIAL_PATH = Path(__file__).resolve().parent / "credential.json"
if not CREDENTIAL_PATH.is_file():
    raise FileNotFoundError(
        f"Credential file not found: {CREDENTIAL_PATH}. "
        f"Copy 'credential.json.example' to 'credential.json' and fill it in."
    )
with open(CREDENTIAL_PATH, "r", encoding="utf-8") as f:
    # read credential
    creds = json.load(f)
    service = creds["service"]
    assert (
        service == SERVICE
    ), "Service in this script must be the same with the credential.json"

CLIENT_ID = f"{SERVICE}-admin"
CLIENT_SECRET = creds.get("secret")
if CLIENT_SECRET is None:
    raise ValueError("No secret provided.")
MQTT_USER = creds.get("mqtt_user")
MQTT_PW = creds.get("mqtt_pw")
if not all([MQTT_USER, MQTT_PW]):
    raise ValueError("MQTT user and password are required.")

# Initialize the token manager once
global_token_manager = KeycloakTokenManager(
    server_url=KEYCLOAK_HOST,
    realm_name=KEYCLOAK_REALM,
    client_id=CLIENT_ID,
    client_secret=CLIENT_SECRET,
)

# Pass the shared manager to the new header class
fiware_header = FiwareHeaderSecureDynamic(
    service=SERVICE,
    service_path=SERVICE_PATH,
    token_manager=global_token_manager,
)

# Initialize clients
cb_client = ContextBrokerClient(
    url=CB_URL, fiware_header=fiware_header, session=requests.Session()
)
iota_client = IoTAClient(
    url=IOTA_URL, fiware_header=fiware_header, session=requests.Session()
)
ql_client = QuantumLeapClient(
    url=QL_URL, fiware_header=fiware_header, session=requests.Session()
)


def init_mqtt_client(
    broker_url: str = MQTT_BROKER_URL,
    username: Optional[str] = MQTT_USER,
    password: Optional[str] = MQTT_PW,
    userdata: Any = None,
    on_message: Optional[Callable] = None,
    keepalive: int = 60,
    use_tls: bool = True,
) -> mqtt.Client:
    """
    Create an MQTTv5 client, set credentials/TLS/callbacks and connect it
    to the broker. The network loop is NOT started; call ``loop_start()``
    (or ``loop_forever()``) on the returned client yourself.

    Args:
        broker_url: Broker URL, e.g. "mqtt://host:8883".
        username: MQTT username (defaults to the one in credential.json).
        password: MQTT password (defaults to the one in credential.json).
        userdata: Object passed as ``userdata`` to all callbacks.
        on_message: Optional ``on_message`` callback.
        keepalive: Keepalive interval in seconds.
        use_tls: Enable TLS (required for the exposed n5geh broker).

    Returns:
        The connected paho MQTT client.
    """
    mqttc = mqtt.Client(
        protocol=mqtt.MQTTv5, callback_api_version=mqtt.CallbackAPIVersion.VERSION2
    )
    mqttc.username_pw_set(username=username, password=password)
    if use_tls:
        mqttc.tls_set()
    if userdata is not None:
        mqttc.user_data_set(userdata)
    if on_message is not None:
        mqttc.on_message = on_message

    url = urlparse(broker_url)
    mqttc.connect(
        host=url.hostname,
        port=url.port,
        keepalive=keepalive,
        clean_start=mqtt.MQTT_CLEAN_START_FIRST_ONLY,
    )
    return mqttc


if __name__ == "__main__":
    print(f"[success] Check Context Broker version:\n  {cb_client.get_version()}\n")
    print(f"[success] Check IoTagent version:\n  {iota_client.get_version()}\n")
    print(f"[success] Check Quantum Leap version:\n  {ql_client.get_version()}\n")
