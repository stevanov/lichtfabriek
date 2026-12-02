"""paho-mqtt glue shared by kubusd and console.

Works with paho-mqtt 1.6 (Raspberry Pi OS Bookworm) and 2.x (Trixie, pip):
the two differ in how a client is constructed and in what the connect and
disconnect callbacks receive.
"""

from __future__ import annotations

import hashlib
import hmac


def new_client(client_id: str, clean_session: bool = True):
    """A paho client using the newest callback API the installed paho has."""
    import paho.mqtt.client as mqtt

    if hasattr(mqtt, "CallbackAPIVersion"):
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                           clean_session=clean_session)
    return mqtt.Client(client_id=client_id, clean_session=clean_session)


def succeeded(reason) -> bool:
    """Is a connect/disconnect reason a success? It is an int in paho 1.x and
    a ReasonCode in 2.x."""
    is_failure = getattr(reason, "is_failure", None)
    if is_failure is not None:
        return not is_failure
    return reason == 0


def disconnect_reason(args: tuple):
    """The reason out of on_disconnect's arguments after (client, userdata):
    `(rc,)` in paho 1.x, `(flags, reason_code, properties)` in 2.x."""
    return args[0] if len(args) == 1 else args[1]


def derived_client_id(role: str, secret: str, salt: str) -> str:
    """A client id that is stable for one installation and unique among
    them, without revealing anything about the key. A public broker drops
    the older of two connections that share an id."""
    digest = hmac.new(secret.encode(), b"lichtfabriek client id\x00" + salt.encode(),
                      hashlib.sha256).hexdigest()
    return f"{role}-{digest[:10]}"
