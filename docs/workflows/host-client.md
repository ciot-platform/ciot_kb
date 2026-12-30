# Host Client

[`tools/ciot_client.py`](../../tools/ciot_client.py) is the shared CIOT client for host tools. It needs the packages in `requirements-tools.txt` and the generated Python protobufs, normally `scripts` in a `ciot_c` checkout.

## Transports

| Transport | Wire format | Notes |
|---|---|---|
| UART | CIOT-S frame | The stream can also carry log text. DTR and RTS are set before the port opens. |
| TCP | CIOT-S frame | Only for firmware that attaches a CIOT-S decoder to its socket interface. |
| HTTP | One message per POST | Use the route and port from the device configuration. |
| MQTT | One message per publish | Topics are named from the device side: the client publishes to the device `sub` topic and listens on its `pub` topic. |

## Matching

A response must have the request `id`, the `RESPONSE` type, and the same interface. The Core can also refuse a request as itself, so an error with the same `id` from the Core or from an undefined interface is accepted. Everything else is kept in `events`.

Requests are sent once. The HTTP exceptions are a 503, which means the Core did not take the message, and a read answered with an older response.

## Results

| Outcome | Reported as |
|---|---|
| The device answered, also with a CIOT error | `Response`, with `ok` and `error_name` |
| No matching response before the deadline | `RequestTimeout` |
| Port, socket, broker, or HTTP failure | `TransportError` |
| HTTP 503 until the deadline | `DeviceBusy` |
| Only data that is not a CIOT message | `DecodeError` |

A timeout on a write does not mean that the device ignored it. Read the state before trying again.

## Secrets

Print messages with `client.redactor.message()`, never directly. Log text is redacted by pattern and by the secrets seen in earlier messages, and lines with binary data are omitted. A secret printed by the device in an unknown format, before the client has seen it, is not recognized, so keep captured logs out of Git.
