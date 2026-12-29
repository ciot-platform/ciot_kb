# CIOT Agent Skills

Project skills are stored in `.github/skills/`. Load the narrowest skill needed for the user's task.

- `ciot-environment-check`: preflight target, SDK, and tool availability.
- `ciot-firmware-build`: build Windows, Linux/WSL, ESP32, ESP32-S3, ESP8266, or nRF52 firmware with a manifest.
- `ciot-firmware-flash`: program ESP32 or nRF52 using a confirmed target/profile.
- `ciot-firmware-run`: run a desktop program or monitor a board for a bounded time, with an evidence bundle.
- `ciot-scenario-run`: run test scenarios and regression suites on a host or a lab board.
- `ciot-issue-validate`: validate the checklist of a GitHub issue with evidence and report the result.
- `ciot-core-inspect`: get config, status, and info through CIOT Core, control GPIO, and restart a board.
- `ciot-device-uart`: interact with a device over CIOT UART.
- `ciot-device-http`: interact with a CIOT HTTP client/server.
- `ciot-device-mqtt`: interact with a CIOT MQTT client.
- `ciot-ota-update`: perform supported ESP32 OTA updates.
- `ciot-nrf-dfu`: perform nRF52 DFU as a distinct update flow.
- `ciot-lab-setup`: collect the user's available hardware inventory and populate local target/serial profiles.
- `ciot-device-map`: discover an unknown device from interface 0 and probe read-only info/status/config capabilities.

All skills are English-first, source-indexed, and subject to the serial-port and destructive-operation policies.
