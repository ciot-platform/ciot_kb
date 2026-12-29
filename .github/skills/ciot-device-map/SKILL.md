---
name: ciot-device-map
description: "Map an unknown CIOT device by probing interface 0 first, then read-only info, status, and config operations for each advertised interface. Use for device discovery, capability inventory, transport diagnostics, and planning later configuration changes."
argument-hint: "transport=uart port=<confirmed-port> baud=115200 protos-root=<generated-python-protos>"
---

# CIOT Device Map

## Goal

Create a read-only capability map for an unknown or partially known CIOT device without changing device configuration.

The probe starts at interface `0` and requests CIOT Core info. The position of each returned interface type is its numeric interface ID. The map then probes `get info`, `get status`, and `get config` for every advertised ID and records success, expected rejection, timeout, or decode failure.

## Preconditions

1. Run `ciot-environment-check` for the selected host and transport.
2. Resolve the confirmed serial profile from local state. Never infer, enumerate-and-pick, or fall back to another port.
3. Provide the root containing generated Python modules for `ciot/proto/v2`, normally `scripts` in a `ciot_c` checkout.
4. Close monitors and firmware tools that already own the selected transport.
5. Confirm framing from the target: this MVP mapper uses CIOT-S framing (`{`, uint16 little-endian payload size, protobuf payload, `}`).
6. Keep this workflow read-only. Do not send interface config payloads, stop/restart commands, OTA, DFU, or save/delete config requests.
7. Resolve the logical device ID and run `check-device` with both operation `map` and the selected `--port`. Stop if disabled, protected, unavailable, unbound, or bound to a different USB identity; do not probe a replacement port.

## Procedure

1. Run `tools/ciot_map.py` with the confirmed port, baud rate, and protobuf root.
2. If the device is USB CDC and needs line control, add `--dtr` and/or `--rts` after confirming that behavior. Do not add reset-affecting control lines merely because a port is silent.
3. Require a successful Core `get info` response before probing child interfaces.
4. Record the interface type list exactly in advertised order. ID 0 is CIOT Core; later list positions are interface IDs, including `UNDEFINED` placeholders.
5. For every ID, probe config, status, and info with separate request IDs and timeout.
6. Do not treat an empty or unsupported response as an implementation success. Preserve the CIOT error name and classify the operation as supported, rejected, or timeout.
7. Redact passwords, keys, tokens, credentials, secrets, and cookies in the generated map. Routes, addresses, interface states, counters, and non-secret config may remain when useful.
8. Save the resulting JSON only in local state outside Git. Never commit a real device map.
9. Before any later set-config operation, read the mapped config and transport constraints again; map evidence is not permission to mutate the device.

## Interpretation

- `supported`: a read operation returned `ERR_OK` with a decodable response.
- `rejected`: the interface answered with a CIOT error such as `ERR_NOT_FOUND`, `ERR_NOT_SUPPORTED`, or `ERR_INVALID_TYPE`; preserve the exact error.
- `timeout`: no response with the request ID and interface arrived before the deadline.
- `transport`: the port failed while the map was running; the message follows the prefix.
- `decode`: framed data arrived but no valid CIOT response did.
- `UNDEFINED`: a valid list slot with no concrete interface; do not compact IDs or shift later interfaces.
- Interfaces such as raw sockets may return generic common data because they have no interface-specific protobuf status/config. Record that limitation rather than inventing a schema.

## Expected examples

- SYS usually supports info, status, and config.
- UART/MQTT/HTTP/GPIO-style interfaces commonly support status and config but may reject info.
- CIOT Core supports info/status; config may be rejected if no Core config payload exists.
- A transport-specific interface config can be valid only on its current host; the mapper does not apply it elsewhere.

## References

- [CIOT Core](../../../docs/core.md)
- [UART interface](../../../docs/interfaces/uart.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
- [Local mapper](../../../tools/ciot_map.py)
- [Host client](../../../docs/workflows/host-client.md)
