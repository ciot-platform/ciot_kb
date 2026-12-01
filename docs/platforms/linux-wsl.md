# Linux and WSL Host Firmware

## Status

Linux desktop build and execution are supported. WSL may host builds and tools, but serial-device access depends on the selected WSL USB/bridge configuration and must be validated before use.

## Choose execution environment

Use Linux natively when device APIs and USB are already available. Use WSL when the toolchain is prepared there and the serial device is explicitly attached or bridged. Do not silently move a Windows serial operation into WSL or a WSL operation into native Windows.

## Build and run

Use the root CMake project and its desktop targets, equivalent to the Windows workflow with POSIX paths and compiler/tooling.

Canonical sources:

- [`CMakeLists.txt`](https://github.com/ciot-platform/ciot_c/blob/develop/CMakeLists.txt)
- [`common/Common.cmake`](https://github.com/ciot-platform/ciot_c/blob/develop/common/Common.cmake)
- [`src/linux/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/linux)
- [`src/mg/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/mg)

## Serial preflight

Before asking for a device path:

1. Confirm that the chosen environment can see USB devices.
2. Confirm the user's selected device path is accessible in that same environment.
3. If no profile exists, ask once for the path and save it locally.
4. If the path does not exist, stop without selecting another path.

Port names are environment-specific. A Windows `COM` name and a WSL `/dev/...` name are different local-state values and must not be guessed from each other.

## WSL-specific concern

A successful host build does not prove that serial or J-Link access is forwarded to WSL. Treat transport availability as a separate preflight and source of actionable errors.
