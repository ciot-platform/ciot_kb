---
name: ciot-environment-check
description: "Check a CIOT C firmware environment for Windows, Linux, WSL, ESP32, or nRF52. Use before build, flash, run, DFU, OTA, or device interaction when prerequisites are unknown."
---

# CIOT Environment Check

## Procedure

1. Identify the requested target explicitly: `windows`, `linux`, `wsl`, `esp32`, `esp32s3`, `esp8266`, or `nrf52-pca10040`.
2. Run `tools/ciot_lab.py resources`. It reports toolchains, sibling repositories, devices, ports, and endpoints, and gives a reason for everything that is blocked. Never guess a path it does not report.
3. For a build, read `targets.<target>.build`.
4. For ESP32 targets, use the activation script or Python interpreter reported for the selected ESP-IDF.
5. For a device, read `devices.<id>.transports` and `devices.<id>.operations`.
6. For a serial workflow, load the local profile for the exact host/target. If absent, use `ciot-lab-setup` to collect one confirmed device/profile selection. Do not choose a fallback.
7. For WSL, verify separately that the intended USB/serial resource is attached or bridged into WSL.
8. Report each prerequisite as present, missing, or unverified with the exact command or file needed next.

## Fail conditions

- Stop if target is ambiguous.
- Stop if a selected serial profile points to an unavailable port; do not select another.
- Stop if an operation would confuse ESP32 OTA with nRF52 DFU.
- Do not install or modify a system toolchain without explicit user approval.

## References

- [Lab resources](../../../docs/workflows/lab-resources.md)
- [Capability matrix](../../../docs/capabilities.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
