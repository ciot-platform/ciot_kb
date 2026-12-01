# CIOT Core and Interfaces

## Purpose

CIOT Core owns interface registration, configuration dispatch, status/info aggregation, event routing, and pending request handling. Interfaces provide transport or domain behavior through the common `ciot_iface_t` contract.

## Canonical entry points

- [`include/ciot.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot.h): target detection, Core lifecycle, config/status/info access, and storage operations.
- [`include/ciot_iface.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_iface.h): interface callbacks, message/event transport, serializer, decoder, and request state.
- [`include/ciot_types.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_types.h): generated protobuf type index.
- [`src/core/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/core): Core implementation.
- [`examples/device/main.c`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/device/main.c): reference composition of Core and interfaces.

Do not copy these definitions into the KB. Read the current file when an exact field or signature is required.

## Workflow model

1. Create each required interface.
2. Initialize and start the interface with its configuration.
3. Register the interface in the Core configuration list.
4. Start the Core.
5. Call the Core task loop and each required platform task loop.
6. Use Core requests for interface operations and configuration persistence.
7. Wait for a matching response or terminal event; do not treat event arrival as success without checking its type and state.

## Config, status, and info

- Per-interface headers expose supported lifecycle, config, and status functions.
- `ciot_get_cfg`, `ciot_get_status`, and `ciot_get_info` are Core-level operations.
- Not every interface defines its own info type or `get_info` function. Use the Core aggregate info operation unless the canonical interface header explicitly provides one.
- `set config` usually means applying an interface request followed by the required `save` operation. A successful apply alone does not prove persistence.

## Request correlation

A workflow must observe the protocol's request identifier, expected interface, response/event type, and timeout. Consult the message and event protobufs in `ciot_protos`; do not recreate their layouts here.

## Failures and busy state

The Core can be busy while a request is pending. Skills must wait for a terminal response/event or report a timeout; they must not issue unrelated requests on the same response channel and assume immediate success.
