---
name: ciot-firmware-run
description: "Run or monitor CIOT C firmware on Windows, Linux, WSL, ESP32, or nRF52. Use for execute, launch, restart, monitor, and log requests."
argument-hint: "target=windows|linux|wsl|esp32|nrf52-pca10040 [executable-or-artifact]"
---

# CIOT Firmware Run

## Procedure

1. Identify the target and the exact executable/artifact to run.
2. Confirm a matching successful build unless the user explicitly selects an existing artifact.
3. For desktop, launch the executable with an explicit working directory and capture normal/error output.
4. For ESP32, program first only when requested, then start `idf.py monitor` with the saved serial profile.
5. For nRF52, reset/run the programmed target and use the board's configured output mechanism or saved runtime UART profile.
6. In WSL, verify the selected device/output is visible before launch.
7. Stop an existing monitor before any flash or binary UART request.
8. Report boot/version evidence when available. Do not infer successful startup from process creation or an open port alone.

## Serial behavior

Do not ask again for a saved port. If unavailable, report it and stop. Reconfiguration requires explicit user request.

## References

- [Windows](../../../docs/platforms/windows.md)
- [Linux and WSL](../../../docs/platforms/linux-wsl.md)
- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
