---
name: ciot-ota-update
description: "Update CIOT firmware with the OTA interface on a supported target. Use for ESP32 OTA start, progress, restart, verification, failure recovery, or rollback."
argument-hint: "target=esp32 url=<firmware-url> artifact=<validated-artifact>"
---

# CIOT OTA Update

## Procedure

1. Confirm the selected target has `supported` OTA in the capability matrix. Reject nRF52 OTA and direct the user to `ciot-nrf-dfu`.
2. Capture current Core info and firmware version.
3. Validate target, partition/artifact compatibility, URL reachability from the device, and rollback/recovery plan.
4. Require explicit user confirmation immediately before sending the OTA start request.
5. Start through the CIOT OTA interface and monitor state/progress/errors until a terminal state.
6. Never start a second OTA while one is active.
7. On requested restart, reconnect and verify expected Core info/version.
8. On failure, report the last state/error; do not retry automatically.
9. Use rollback only when supported and explicitly approved.

## Prohibited inputs

- firmware binaries committed to the KB;
- private keys/signing secrets;
- token-bearing update URLs in logs or docs;
- a generic public URL assumed to be reachable from the device.

## References

- [OTA workflow](../../../docs/workflows/ota.md)
- [Capability matrix](../../../docs/capabilities.md)
