---
name: ciot-firmware-build
description: "Build CIOT C firmware or examples on Windows, Linux, WSL, ESP32, ESP32-S3, ESP8266, or nRF52 PCA10040. Use for compile, configure, clean, or target build requests."
argument-hint: "target=windows|linux|wsl|esp32|esp32s3|esp8266|nrf52-pca10040 [project]"
---

# CIOT Firmware Build

## Procedure

1. Run `tools/ciot_lab.py build --target <target>`, adding `--project` or `--sdkconfig` only when the request names another project or configuration.
2. On `blocked`, report the listed reasons. Do not install tools or switch target, SDK, or host.
3. On `fail`, read the log named in the output, starting from the first error, and report the source location.
4. On `pass`, report the commit, the dirty state, the test totals, and the artifact paths. Use the manifest as the input for programming.
5. Do not copy artifacts into this repository, and do not publish an image whose manifest shows `wifi_settings_file: true`.

Use an existing VS Code build task only when the user asks for it: it writes to the checkout and has no manifest.

## Safety

A build may regenerate protocol code only when explicitly requested and the canonical `ciot_protos`/generator inputs are available. Never hand-edit generated protobuf files as a workaround.

## References

- [Firmware build](../../../docs/workflows/firmware-build.md)
- [Windows](../../../docs/platforms/windows.md)
- [Linux and WSL](../../../docs/platforms/linux-wsl.md)
- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
