---
name: ciot-core-inspect
description: "Inspect CIOT Core config, status, info, interfaces, and request state. Use when the user asks to get or set CIOT config, get status, get info, or diagnose Core routing."
argument-hint: "target=... transport=uart|http|mqtt iface=<name> operation=get-config|get-status|get-info|set-config"
---

# CIOT Core Inspect

## Procedure

1. Identify target, transport, requested iface/Core scope, and operation.
2. Resolve transport connectivity under its own policy. UART must use the saved port or ask once if none exists.
3. Inspect the current `ciot_msg`/request definitions and iface headers before constructing a request; do not copy or guess fields.
4. For get operations, send exactly one correlated request and wait for its response/event or timeout.
5. For set config, distinguish apply from save. After apply, use the Core persistence operation only when requested or required by the workflow.
6. For info, use `ciot_get_info`/Core aggregate behavior unless the iface explicitly exposes its own info operation.
7. Decode and report status/error/state without exposing credentials or secret config fields.
8. If the Core remains busy, report the pending request/timeout instead of sending unrelated requests on the same channel.
9. For GPIO and for a restart through SYS, use `tools/ciot_lab.py gpio` and `restart` instead of building the requests. Report the `evidence` level with the result: `simulated` says nothing about a physical pin.

## References

- [Hardware control](../../../docs/workflows/hardware-control.md)
- [CIOT Core](../../../docs/core.md)
- [UART](../../../docs/interfaces/uart.md)
- [HTTP](../../../docs/interfaces/http.md)
- [MQTT](../../../docs/interfaces/mqtt.md)
