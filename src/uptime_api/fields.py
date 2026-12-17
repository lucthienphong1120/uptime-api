"""Monitor field catalogue and secret detection."""

from __future__ import annotations

import re
from typing import Any

# Every writable monitor field returned by Kuma 1.23.x and 2.5.x, with the value a freshly created
# monitor has. Used to reject typos, and to leave defaults out of exports.
# docker_host, proxyId and remote_browser are numeric IDs: those resources are out of scope.
MONITOR_DEFAULTS: dict[str, Any] = {
    "url": None,
    "wsIgnoreSecWebsocketAcceptHeader": False,
    "wsSubprotocol": "",
    "method": "GET",
    "hostname": None,
    "port": None,
    "location": None,
    "protocol": None,
    "maxretries": 0,
    "subtype": None,
    "timeout": 48,
    "interval": 60,
    "retryInterval": 60,
    "retryOnlyOnStatusCodeFailure": False,
    "resendInterval": 0,
    "keyword": None,
    "invertKeyword": False,
    "expiryNotification": True,
    "domainExpiryNotification": False,
    "ignoreTls": False,
    "upsideDown": False,
    "packetSize": 56,
    "maxredirects": 10,
    "accepted_statuscodes": ["200-299"],
    "dns_resolve_type": None,
    "dns_resolve_server": None,
    "docker_container": None,
    "docker_host": None,
    "proxyId": None,
    "mqttTopic": None,
    "mqttSuccessMessage": None,
    "mqttCheckType": "keyword",
    "databaseQuery": None,
    "authMethod": None,
    "grpcUrl": None,
    "grpcProtobuf": None,
    "grpcMethod": None,
    "grpcServiceName": None,
    "grpcEnableTls": False,
    "radiusCalledStationId": None,
    "radiusCallingStationId": None,
    "game": None,
    "gamedigGivenPortOnly": True,
    "httpBodyEncoding": None,
    "jsonPath": None,
    "expectedValue": None,
    "system_service_name": None,
    "kafkaProducerTopic": None,
    "kafkaProducerBrokers": None,
    "kafkaProducerSsl": False,
    "kafkaProducerAllowAutoTopicCreation": False,
    "kafkaProducerMessage": None,
    "cacheBust": False,
    "remote_browser": None,
    "screenshot_delay": 0,
    "snmpOid": None,
    "jsonPathOperator": None,
    "snmpVersion": "2c",
    "snmpV3Username": None,
    "smtpSecurity": None,
    "rabbitmqNodes": None,
    "conditions": [],
    "ntpStratumThreshold": 5,
    "ntpTimeOffsetThreshold": 1000,
    "ntpRootDispersionThreshold": 500,
    "ipFamily": None,
    "sftpPath": None,
    "sshAuthMethod": "password",
    "ping_numeric": True,
    "ping_count": 1,
    "ping_per_request_timeout": 2,
    "saveResponse": False,
    "saveErrorResponse": True,
    "responseMaxLength": 1024,
    "headers": None,
    "body": None,
    "grpcBody": None,
    "grpcMetadata": None,
    "basic_auth_user": None,
    "basic_auth_pass": None,
    "oauth_client_id": None,
    "oauth_client_secret": None,
    "oauth_token_url": None,
    "oauth_scopes": None,
    "oauth_audience": None,
    "oauth_auth_method": None,
    "bearer_token": None,
    "gamedigToken": None,
    "pushToken": None,
    "databaseConnectionString": None,
    "radiusUsername": None,
    "radiusPassword": None,
    "radiusSecret": None,
    "mqttUsername": None,
    "mqttPassword": None,
    "mqttWebsocketPath": None,
    "authWorkstation": None,
    "authDomain": None,
    "tlsCa": None,
    "tlsCert": None,
    "tlsKey": None,
    "kafkaProducerSaslOptions": None,
    "rabbitmqUsername": None,
    "rabbitmqPassword": None,
    "sshUsername": None,
    "sshPassword": None,
    "sshPrivateKey": None,
    "sshPassphrase": None,
}

# Monitor fields added in Uptime Kuma 2.x. Kuma 1.x rejects them with a raw SQL error on create and
# silently ignores them on edit.
KUMA_2_FIELDS = frozenset({
    "wsIgnoreSecWebsocketAcceptHeader",
    "wsSubprotocol",
    "location",
    "protocol",
    "subtype",
    "retryOnlyOnStatusCodeFailure",
    "domainExpiryNotification",
    "mqttCheckType",
    "system_service_name",
    "cacheBust",
    "remote_browser",
    "screenshot_delay",
    "snmpOid",
    "jsonPathOperator",
    "snmpVersion",
    "snmpV3Username",
    "smtpSecurity",
    "rabbitmqNodes",
    "conditions",
    "ntpStratumThreshold",
    "ntpTimeOffsetThreshold",
    "ntpRootDispersionThreshold",
    "ipFamily",
    "sftpPath",
    "sshAuthMethod",
    "ping_numeric",
    "ping_count",
    "ping_per_request_timeout",
    "saveResponse",
    "saveErrorResponse",
    "responseMaxLength",
    "oauth_audience",
    "bearer_token",
    "gamedigToken",
    "mqttWebsocketPath",
    "rabbitmqUsername",
    "rabbitmqPassword",
    "sshUsername",
    "sshPassword",
    "sshPrivateKey",
    "sshPassphrase",
})

MONITOR_KEYS = frozenset(MONITOR_DEFAULTS) | {
    "name", "type", "active", "description", "group", "notifications", "tags",
}
GROUP_KEYS = frozenset({"name", "active", "description", "parent"})
INT_FIELDS = frozenset(
    k for k, v in MONITOR_DEFAULTS.items() if isinstance(v, int) and not isinstance(v, bool)
) | {"port"}

_SECRET_KEY = re.compile(
    r"pass|secret|token(?!_url)|chat_?id|headers|metadata|connectionstring|sasl|credential"
    r"|webhook_?url|(?:api|private|tls|access|auth|user|integration|routing|device|send|app)_?key",
    re.IGNORECASE,
)
_URL_USERINFO = re.compile(r"^[a-z][a-z0-9+.-]*://[^/@\s]+@", re.IGNORECASE)
_ANY_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_PUBLIC_NOTIFICATION_URLS = {"telegramServerUrl"}


def is_secret(key: str, value: Any, notification: bool = False) -> bool:
    """Tell whether a field value must be masked in plans and exports.

    Notification providers often put the credential in a URL, so every URL of a
    notification counts as a secret.
    """
    if value is None or value == "" or isinstance(value, bool):
        return False
    if _SECRET_KEY.search(key):
        return True
    if not isinstance(value, str):
        return False
    if _URL_USERINFO.match(value):
        return True
    return notification and key not in _PUBLIC_NOTIFICATION_URLS and bool(_ANY_URL.match(value))
