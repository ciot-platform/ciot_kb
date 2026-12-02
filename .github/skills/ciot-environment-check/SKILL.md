---
name: ciot-environment-check
description: "Check a CIOT C firmware environment for Windows, Linux, WSL, ESP32, or nRF52. Use before build, flash, run, DFU, OTA, or device interaction when prerequisites are unknown."
---

# CIOT Environment Check

## Procedure

1. Identify the requested target explicitly: `windows`, `linux`, `wsl`, `esp32`, or `nrf52-pca10040`.
2. Confirm the checkout and canonical sibling repositories are available; never guess missing paths.
3. For desktop targets, verify CMake, compiler, linker, and the selected generator.
4. For ESP32, verify ESP-IDF, its Python interpreter, target selection, and build directory.
5. For nRF52 PCA10040, verify GNU Arm GCC, Nordic SDK configuration, and `nrfjprog`/J-Link.
6. For a serial workflow, load the local profile for the exact host/target. If absent, use `ciot-lab-setup` to collect one confirmed device/profile selection. Do not choose a fallback.
7. For WSL, verify separately that the intended USB/serial resource is attached or bridged into WSL.
8. Report each prerequisite as present, missing, or unverified with the exact command or file needed next.

## Fail conditions

- Stop if target is ambiguous.
- Stop if a selected serial profile points to an unavailable port; do not select another.
- Stop if an operation would confuse ESP32 OTA with nRF52 DFU.
- Do not install or modify a system toolchain without explicit user approval.

## References

- [Capability matrix](../../../docs/capabilities.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
