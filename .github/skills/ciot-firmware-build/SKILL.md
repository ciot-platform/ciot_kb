---
name: ciot-firmware-build
description: "Build CIOT C firmware or examples on Windows, Linux, WSL, ESP32, or nRF52 PCA10040. Use for compile, configure, clean, or target build requests."
argument-hint: "target=esp32|windows|linux|wsl|nrf52-pca10040 [target-name]"
---

# CIOT Firmware Build

## Procedure

1. Run `ciot-environment-check` for the selected target.
2. Inspect the canonical build entry point before constructing commands:
   - desktop: root `CMakeLists.txt` and `common/Common.cmake`;
   - ESP32: `examples/esp32/CMakeLists.txt` and the ESP-IDF task configuration;
   - nRF52: `examples/nrf/pca10040/armgcc/Makefile` and `common/common.mk`.
3. Prefer the existing VS Code build task when it exactly matches the requested target.
4. Use an out-of-tree build directory and preserve the project's configured target.
5. Run the build and capture warnings/errors with target, command, and output directory.
6. On failure, inspect the configured compiler/SDK path and the reported source location. Do not silently switch host, generator, SDK, or target.
7. Report artifacts by type and path without copying them into this repository.

## Safety

A build may regenerate protocol code only when explicitly requested and the canonical `ciot_protos`/generator inputs are available. Never hand-edit generated protobuf files as a workaround.

## References

- [Windows](../../../docs/platforms/windows.md)
- [Linux and WSL](../../../docs/platforms/linux-wsl.md)
- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
