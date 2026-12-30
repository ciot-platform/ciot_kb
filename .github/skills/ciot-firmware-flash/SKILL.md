---
name: ciot-firmware-flash
description: "Program CIOT C firmware onto ESP32 or nRF52 PCA10040. Use for flash, program, erase, or J-Link programming requests."
argument-hint: "target=esp32|nrf52-pca10040 [artifact]"
---

# CIOT Firmware Flash

## Procedure

1. Identify target, artifact, and programming method explicitly.
2. Run the target build check and confirm the artifact exists and matches the target.
3. For UART-based ESP32 programming, load the device's saved serial profile. If absent, ask once; never default or fall back.
4. Acquire the device lease, then stop your own monitors or serial clients on the port.
5. Run `check-device` with the same `--owner` for the exact operation (`flash`, `reset`, `erase`, or `recover`), with `--port` for serial programming. Exit code 0 authorizes it without another confirmation. If the grant is missing, stop and ask the user to grant it.
6. For ESP32, use the existing ESP-IDF flash command/task and the confirmed port profile.
7. For nRF52 PCA10040, use the Makefile's `nrfjprog`/J-Link flow. A runtime UART profile is not a J-Link programmer selection.
8. Reset the target only after the programmed artifact and target are confirmed.
9. Report success, reset result, and exact artifact, then release the lease. Do not delete old firmware recovery information.

## Hard stops

- `check-device` blocked or device leased by another session: stop;
- eFuse, secure boot, flash encryption, or readback protection requested: refuse;
- saved port unavailable: stop without selecting another;
- artifact/target mismatch: stop;
- ambiguous `erase`/`recover` scope: ask before acting;
- nRF52 DFU requested: use `ciot-nrf-dfu`, not programmer flashing.

## References

- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
- [Lab protection, grants, and leases](../../../docs/workflows/lab-protection.md)
