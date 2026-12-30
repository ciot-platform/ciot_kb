---
name: ciot-nrf-dfu
description: "Update nRF52 firmware through the Nordic/CIOT DFU workflow. Use for nRF52 PCA10040 DFU entry, image/init packet delivery, reset, and verification."
argument-hint: "target=nrf52-pca10040 transport=uart|ble|usb artifact=<validated-image>"
---

# nRF52 DFU

## Procedure

1. Confirm the target is nRF52 PCA10040 and that the required bootloader, transport, init packet, and application image are available.
2. For UART transport, load the saved profile. If absent, ask exactly once and save only after confirmation.
3. Acquire the device lease and run `check-device --operation read --owner <owner>`, then verify the current application/Core version when reachable.
4. Run `check-device --operation dfu --owner <owner>` before entering DFU or replacing firmware. If the grant is missing, stop and ask the user to grant it.
5. Enter DFU using the supported system/CIOT/board path from the implementation evidence.
6. Send object/session data using the current nRF DFU contract; consult the proto/header rather than reproducing packet layouts.
7. Observe object and terminal results; do not report completion after transport close alone.
8. Reset/reconnect and verify firmware identity/version.
9. If bootloader compatibility is unknown, mark validation blocked and do not claim an end-to-end update.
10. Release the lease after the final verification.

## Distinction

- `nrfjprog` programming is a developer/programmer workflow.
- DFU is an in-field firmware replacement workflow through a DFU transport.
- OTA HTTP is disabled in the reference nRF config and is not a synonym for DFU.

## References

- [nRF52 DFU](../../../docs/workflows/nrf52-dfu.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
- [Lab protection, grants, and leases](../../../docs/workflows/lab-protection.md)
