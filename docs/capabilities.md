# Capability Matrix

Status is target-specific and must be updated when source support or bench validation changes.

| Capability | Windows | Linux/WSL | ESP32 | ESP8266 | nRF52 PCA10040 |
|---|---|---|---|---|---|
| Host firmware build | `supported` | `supported` | n/a | n/a | n/a |
| Host firmware execution | `supported` | `supported` | n/a | n/a | n/a |
| Embedded build | n/a | n/a | `supported` | `supported` | `supported` |
| Program/flash | n/a | n/a | `supported` | `supported` | `supported` |
| Runtime monitor | `partial` | `partial` | `supported` | `supported` | `partial` |
| UART interaction | `partial` | `not_supported` | `supported` | `partial` | `partial` |
| GPIO control | `partial` | `partial` | `partial` | `partial` | `not_supported` |
| HTTP interaction | `supported` | `supported` | `supported` | `supported` | `not_supported` |
| MQTT interaction | `partial` | `partial` | `partial` | `partial` | `not_supported` |
| OTA interface | `not_supported` | `not_supported` | `supported` | `partial` | `not_supported` |
| DFU | n/a | n/a | n/a | n/a | `partial` |

## Notes on `partial` and `not_supported`

- UART: the [Linux driver](https://github.com/ciot-platform/ciot_c/blob/develop/src/linux/ciot_uart.c) is a stub. The [ESP8266 driver](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp8266/ciot_uart.c) was run only on UART 0 with its default pins, and without RS-485, which it does not support. The nRF52 example selects a UART number that the [nRF52 driver](https://github.com/ciot-platform/ciot_c/blob/develop/src/nrf/ciot_uart.c) rejects.
- GPIO: Windows and Linux keep pin states in memory only, and so does the [nRF52 driver](https://github.com/ciot-platform/ciot_c/blob/develop/src/nrf/ciot_gpio.c), although real pins exist there. No platform can stop the interface. The ESP32 and ESP32-S3 drivers passed `gpio-output`, and the ESP8266 driver has not been run on a board.
- MQTT: CIOT requests over MQTT work, but the publish request of the API is rejected on every target by [`ciot_mqtt_client_base.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/common/ciot_mqtt_client_base.c) ([ciot_c#154](https://github.com/ciot-platform/ciot_c/issues/154)). On Windows and Linux, the client does not connect again by itself ([ciot_c#155](https://github.com/ciot-platform/ciot_c/issues/155)), and it can be reported as disconnected after it was moved to another broker ([ciot_c#166](https://github.com/ciot-platform/ciot_c/issues/166)).
- ESP8266 OTA: an update can start, but stop and rollback are [not implemented](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp8266/ciot_ota.c).
- DFU: no end-to-end update has been validated.

The [suite table](workflows/scenarios.md#suites) shows what has been run, on which target, and with which result. An embedded `supported` that it does not list as run comes from the sources and earlier bench use, not from a scenario.

## Source evidence

- Target detection and public Core API: [`include/ciot.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot.h)
- Desktop source composition: [`common/Common.cmake`](https://github.com/ciot-platform/ciot_c/blob/develop/common/Common.cmake)
- ESP32 example: [`examples/esp32/`](https://github.com/ciot-platform/ciot_c/tree/develop/examples/esp32)
- ESP8266 example and platform sources: [`examples/esp8266/`](https://github.com/ciot-platform/ciot_c/tree/develop/examples/esp8266) and [`src/esp8266/`](https://github.com/ciot-platform/ciot_c/tree/develop/src/esp8266)
- nRF52 example and target: [`examples/nrf/`](https://github.com/ciot-platform/ciot_c/tree/develop/examples/nrf)
- nRF52 feature configuration: [`examples/nrf/ciot_custom_config.h`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/nrf/ciot_custom_config.h)

## Important target differences

- Windows and Linux use CMake and platform sources plus Mongoose for supported network backends.
- ESP32 uses ESP-IDF and the platform sources under `src/esp32/`. ESP32-S3 uses the same Wi-Fi/HTTP/MQTT/OTA paths, but not the ESP32-classic internal EMAC Ethernet implementation.
- ESP8266 uses the ESP8266 RTOS SDK, Xtensa LX106 toolchain, and `src/esp8266/`; it does not use the newer ESP32 `esp_netif` backend.
- nRF52 PCA10040 uses ARM GCC/Nordic SDK and the sources under `src/nrf/`.
- nRF52 has `CIOT_CONFIG_FEATURE_OTA` disabled and `CIOT_CONFIG_FEATURE_DFU` enabled in the reference example.
- Windows/Linux OTA is not considered supported merely because a public OTA header exists; inspect the platform implementation before changing this matrix.

## Tooling portability

Shared KB tools and skills are required to run on both Windows and Linux. The same local-state schema and no-fallback policy apply on both systems. WSL is a separate Linux host profile, and its USB/serial reachability requires an independent preflight. Static/unit tests are not a substitute for a Linux or WSL hardware validation run.
