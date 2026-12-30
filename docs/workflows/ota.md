# OTA Workflow

## Scope

This workflow applies to an implemented OTA backend, primarily ESP32 in the MVP. nRF52 uses DFU instead. Windows and Linux are not treated as OTA targets.

## Source index

- public OTA API: [`include/ciot_ota.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_ota.h)
- protocol: [`ciot/proto/v2/ota.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/ota.proto)
- ESP32 implementation: [`src/esp32/ciot_ota.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/esp32/ciot_ota.c)

## Preconditions

- the target currently supports and enables OTA;
- the firmware artifact is trusted and compatible with the target and partition layout;
- the URL is reachable from the target, not only from the host;
- sufficient storage/partition space exists;
- `check-device --operation ota` allows the selected device;
- a rollback/recovery plan exists before changing the running firmware.

## Procedure

1. Record the current device and Core info, including current version.
2. Verify the target, artifact, URL, and restart policy against the task; ask the user only when one of them is ambiguous.
3. Start OTA through CIOT Core/interface request.
4. Observe state, bytes, errors, and terminal events using the current OTA protocol.
5. Do not start another update while the OTA interface is active.
6. On restart, reconnect and confirm the expected application version through Core info.
7. If validation fails, use the platform rollback procedure when supported or stop and require manual recovery.

## Failure handling

Distinguish URL/network failure, partition/image validation, write failure, timeout, terminal state failure, and post-restart version mismatch. Do not rerun automatically. Report the last observed state and source location for diagnosis.

## Privacy and artifact handling

Do not commit firmware binaries, signed package credentials, private keys, or update URLs that contain tokens.
