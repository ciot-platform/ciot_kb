---
name: ciot-ota-update
description: "Update CIOT firmware with the OTA interface on a supported target. Use for ESP32 OTA start, progress, restart, verification, failure recovery, or rollback."
argument-hint: "target=esp32 url=<firmware-url> artifact=<validated-artifact>"
---

# CIOT OTA Update

## Procedure

1. Confirm the selected target has `supported` OTA in the capability matrix. Reject nRF52 OTA and direct the user to `ciot-nrf-dfu`.
2. Acquire the device lease and run `check-device --operation read --owner <owner>`, then capture current Core info and firmware version.
3. Validate target, partition/artifact compatibility, URL reachability from the device, and rollback/recovery plan. An `http` network fixture can serve the image from this host.
4. Run `check-device --operation ota --owner <owner>` immediately before sending the OTA start request. If the grant is missing, stop and ask the user to grant it.
5. Start through the CIOT OTA interface and monitor state/progress/errors until a terminal state.
6. Never start a second OTA while one is active.
7. On requested restart, reconnect and verify expected Core info/version.
8. On failure, report the last state/error; do not retry automatically.
9. Use rollback only when the target supports it; the `ota` grant covers it.
10. Release the lease after the final verification.

## Prohibited inputs

- firmware binaries committed to the KB;
- private keys/signing secrets;
- token-bearing update URLs in logs or docs;
- a generic public URL assumed to be reachable from the device.

## References

- [OTA workflow](../../../docs/workflows/ota.md)
- [Network fixtures](../../../docs/workflows/network-fixtures.md)
- [Capability matrix](../../../docs/capabilities.md)
- [Lab protection, grants, and leases](../../../docs/workflows/lab-protection.md)
