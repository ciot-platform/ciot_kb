---
name: ciot-firmware-run
description: "Run or monitor CIOT C firmware on Windows, Linux, WSL, ESP32, or nRF52. Use for execute, launch, restart, monitor, and log requests."
argument-hint: "target=windows|linux|wsl|esp32|nrf52-pca10040 [executable-or-artifact]"
---

# CIOT Firmware Run

## Procedure

1. Identify the target and the exact program or device ID.
2. For a desktop program, build the host target first, then run `tools/ciot_lab.py run --program <name>`. Add `--expect <regex>` for each line that proves the expected behavior.
3. For a board, resolve its registered device ID, take a lease, and run `tools/ciot_lab.py monitor --device <id> --owner <owner>`. Program it first only when requested.
4. Choose `--seconds` long enough for the behavior under test. Both commands stop by themselves and release the process or the port.
5. For nRF52, use the saved runtime UART profile. RTT output is not recorded by this command.
6. In WSL, verify the selected device/output is visible before launch.
7. Do not run a monitor during a flash or a binary UART request: the port has one user at a time.
8. Report the `result`, the `reasons`, and the bundle path. A `pass` without `--expect` only means that no fault was seen.

Use `idf.py monitor` only when the user asks for an interactive session or decoded backtraces: it keeps no evidence.

## Serial behavior

Do not ask again for a saved port. If unavailable, report it and stop. Reconfiguration requires explicit user request.

## References

- [Run evidence](../../../docs/workflows/run-evidence.md)
- [Windows](../../../docs/platforms/windows.md)
- [Linux and WSL](../../../docs/platforms/linux-wsl.md)
- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
