# ESP32 Firmware

## Status

ESP32 build, UART programming, execution/monitoring, Core interfaces, network interaction, and OTA are part of the MVP. The exact devkit port is never fixed in this repository.

## Preconditions

- ESP-IDF environment and Python are available;
- the selected target/example is configured;
- a local ESP32 serial profile exists or the user explicitly selects and confirms a port;
- no other process owns the serial port.

## Build

Use [`ciot_lab.py build`](../workflows/firmware-build.md), which finds ESP-IDF by itself and records what was built. For interactive work, the configured ESP-IDF extension task or `idf.py` with an explicit build directory also works.

Canonical sources:

- [`examples/esp32/CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/esp32/CMakeLists.txt)
- [`examples/esp32/main/CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/esp32/main/CMakeLists.txt)
- [VS Code tasks](https://github.com/ciot-platform/ciot_c/blob/develop/.vscode/tasks.json)
- [`src/esp32/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/esp32)

## Program and run

1. Resolve the saved local port profile.
2. Stop any monitor or serial client using it.
3. Build before programming unless an existing validated artifact was explicitly selected.
4. Program over UART with [`ciot_lab.py flash`](../workflows/firmware-flash.md), which also restarts the target.
5. Record the output with [`ciot_lab.py monitor`](../workflows/run-evidence.md), or run a [scenario](../workflows/scenarios.md).

The skill must not substitute another detected port when the saved port is unavailable.

## Runtime checks

- Confirm boot logs contain the expected application identity/version from current config.
- Stop the monitor before starting a binary UART client.
- For network checks, obtain the current endpoint/config through CIOT Core rather than assuming an address or topic.

## Target Selection and Ethernet Gating Guidance

- ESP32-S3 must use a separate build directory and target configuration from ESP32 classic.
- The internal Ethernet MAC implementation in `src/esp32/ciot_eth.c` is ESP32-classic-only; do not enable that backend for ESP32-S3. Wi-Fi remains separate and supported.
