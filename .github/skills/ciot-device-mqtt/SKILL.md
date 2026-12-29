---
name: ciot-device-mqtt
description: "Interact with the CIOT MQTT client. Use for broker connectivity, config, status, publish, subscribe, last will, topic, QoS, or retain tasks."
argument-hint: "target=windows|linux|wsl|esp32 operation=connect|publish|subscribe|status"
---

# CIOT Device MQTT

## Procedure

1. Confirm MQTT is enabled for the selected target; stop if the target config disables it.
2. Inspect the MQTT client protobuf/header and current config before constructing an operation.
3. Inject broker credentials from the user's local secret store/environment; never write them to the KB or logs.
4. Verify broker reachability, TLS requirements, and client identity. For reconnection and timeout tests, start an `mqtt` network fixture instead of using a public broker.
5. Apply/start the interface and wait for a connected or terminal error event.
6. For publish, provide topic, QoS, retain, payload, and timeout explicitly.
7. For subscribe, provide topic/QoS and inspect received CIOT message correlation before dispatching responses.
8. Redact URLs/user/password fields from diagnostics unless the user explicitly needs a non-secret host/port.

## Target boundary

The nRF52 PCA10040 reference config disables MQTT. Do not recommend it as supported for that target without a changed feature matrix and corresponding network stack validation.

## References

- [MQTT interface](../../../docs/interfaces/mqtt.md)
- [Network fixtures](../../../docs/workflows/network-fixtures.md)
- [Capability matrix](../../../docs/capabilities.md)
