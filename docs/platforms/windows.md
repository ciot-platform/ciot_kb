# Windows Host Firmware

## Status

Desktop build and execution are supported. Network backends are supplied by the Mongoose integration where enabled. UART hardware behavior and device access require bench validation for the selected adapter.

## Preconditions

- CMake and the configured C/C++ compiler are available;
- sibling `ciot_protos` content required by generated protocol sources is available when regeneration is needed;
- the repository checkout is trusted and no local configuration contains credentials;
- for serial access, a profile exists or the user explicitly selects a port once.

## Build

Start from the root `CMakeLists.txt`. Use an out-of-tree build directory and select the desired desktop target. The root configuration currently adds the examples and tests.

Canonical sources:

- [`CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/CMakeLists.txt)
- [`common/Common.cmake`](https://github.com/ciot-platform/ciot_c/blob/develop/common/Common.cmake)
- [`examples/device/CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/device/CMakeLists.txt)
- [`tests/CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/tests/CMakeLists.txt)

## Run

Run the built executable from its build output directory. For device examples, use the configured UART or network interface and terminate the process before opening the same serial resource in another tool.

## Serial rules

- Do not hardcode a `COM` port.
- List candidates for the user only when a saved profile does not exist.
- Prompt once, save the confirmed choice outside Git, and reuse it.
- If it disappears, report the exact saved port and fail without selecting another.

## Known limitation

The desktop OTA implementation is not sufficient evidence of supported OTA. Check the current platform source and [capability matrix](../capabilities.md).
