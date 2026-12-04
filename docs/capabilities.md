# Capability Matrix

Status is target-specific and must be updated when source support or bench validation changes.

| Capability | Windows | Linux/WSL | ESP32 | ESP8266 | nRF52 PCA10040 |
|---|---|---|---|---|---|
| Host firmware build | `supported` | `supported` | n/a | n/a | n/a |
| Host firmware execution | `supported` | `supported` | n/a | n/a | n/a |
| Embedded build | n/a | n/a | `supported` | `supported` | `supported` |
| Program/flash | n/a | n/a | `supported` | `supported` | `supported` |
| Runtime monitor | `partial` | `partial` | `supported` | `supported` | `partial` |
| UART interaction | `partial` | `partial` | `supported` | `supported` | `supported` |
| HTTP interaction | `supported` | `supported` | `supported` | `supported` | `not_supported` |
| MQTT interaction | `supported` | `supported` | `supported` | `supported` | `not_supported` |
| OTA interface | `not_supported` | `not_supported` | `supported` | `supported` | `not_supported` |
| DFU | n/a | n/a | n/a | n/a | `partial` |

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
