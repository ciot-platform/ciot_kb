---
name: ciot-device-uart
description: "Interact with CIOT firmware over UART. Use for serial communication, get config, set config, status, info, request/response, and raw device monitoring."
argument-hint: "target=esp32|nrf52|windows|linux|wsl operation=<task>"
---

# CIOT Device UART

## Procedure

1. Resolve the exact host, target, and runtime profile.
2. Load the saved serial port. If no saved value exists, list candidates, ask once, validate, and save after confirmation.
3. Stop monitor/programmer processes that own the port.
4. Read the current UART config and decoder/framing source references. Do not guess baud or framing.
5. Open the port and send only a complete request using the CIOT serializer/decoder selected by the firmware.
6. Wait for a correlated response/event or configured timeout.
7. For config/status/info tasks, route the request through `ciot-core-inspect` semantics.
8. Close the port on completion, error, or interruption.

## Hard stops

- unavailable saved port: report and stop;
- no framing/decoder evidence: stop and inspect the target composition;
- port busy: identify the likely owner and stop;
- automatic port fallback is forbidden.

## References

- [UART interface](../../../docs/interfaces/uart.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
