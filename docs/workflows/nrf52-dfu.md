# nRF52 DFU Workflow

## Scope

The nRF52 PCA10040 reference build uses DFU for firmware replacement and disables the CIOT OTA feature. This workflow is separate from ESP32 OTA and from `nrfjprog` application programming.

The nRF52840 dongle is written only over DFU, by `ciot_lab.py flash`. See [nRF52840 dongle](../platforms/nrf52840-pca10059.md).

## Source index

- DFU protocol: [`ciot/proto/v2/dfu.proto`](https://github.com/ciot-platform/ciot_protos/blob/main/ciot/proto/v2/dfu.proto)
- common declarations: [`include/ciot_dfu.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_dfu.h)
- nRF DFU declarations/implementation: [`include/ciot_dfu_nrf.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_dfu_nrf.h), [`src/common/ciot_dfu_nrf.c`](https://github.com/ciot-platform/ciot_c/blob/develop/src/common/ciot_dfu_nrf.c)
- system request entry points: [`include/ciot_sys.h`](https://github.com/ciot-platform/ciot_c/blob/develop/include/ciot_sys.h)
- feature config: [`examples/nrf/ciot_custom_config.h`](https://github.com/ciot-platform/ciot_c/blob/develop/examples/nrf/ciot_custom_config.h)

## Preconditions

- bootloader and application layout support the selected DFU mode;
- firmware init packet and application image are prepared with compatible version/CRC/signing assumptions;
- the transport is identified explicitly;
- a saved serial selection exists for UART DFU, or the user confirms it once;
- `check-device --operation dfu` allows the selected device.

## Procedure

1. Capture current Core/system info and firmware version when reachable.
2. Confirm transport, image set, target identity, and update semantics.
3. Enter DFU mode through the supported CIOT/system path or documented board mechanism.
4. Send DFU objects through the selected transport using the implementation contract.
5. Observe each object/session result.
6. Reset or reconnect as required by the DFU backend.
7. Verify the new firmware identity and version.

## Limits

A bootloader-capable target is not proven by `CIOT_CONFIG_FEATURE_DFU` alone. If the bench board lacks the matching bootloader/artifacts, mark runtime validation blocked and do not claim end-to-end DFU support.
