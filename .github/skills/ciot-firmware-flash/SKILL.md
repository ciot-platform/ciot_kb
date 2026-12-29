---
name: ciot-firmware-flash
description: "Program, reset, erase, or recover a registered ESP32, ESP32-S3, or nRF52 PCA10040 board with CIOT C firmware. Use for flash, program, erase, reset, recovery, or J-Link programming requests."
argument-hint: "device=<id> operation=flash|reset|erase|recover [manifest]"
---

# CIOT Firmware Flash

## Procedure

1. Identify the registered device ID, the operation, and the build manifest. Build first with `ciot-firmware-build` when there is no manifest for the requested source.
2. Stop monitors or serial clients that own the port, and acquire the device lease.
3. Run `tools/ciot_lab.py flash|reset|erase|recover --device <id> --owner <owner>`, with `--manifest <path>` for `flash`. The command checks the grant, lease, port, image, and chip itself.
4. If the grant is missing, stop and ask the user to grant it. If no serial profile is saved, ask once for the port; never default or fall back.
5. After `flash`, prove that the firmware runs with `tools/ciot_lab.py monitor` or a CIOT request.
6. When a board no longer answers, run `recover`. Save a known-good image beforehand by flashing the testbench with `--save-known-good`.
7. Report the result, the image commit, and the bundle path, then release the lease.

## Hard stops

- result `blocked`: report the reason, do not work around it with esptool, `nrfjprog`, or `idf.py` directly;
- `needs_human` is true: stop using the device, and never clear the mark yourself;
- eFuse, secure boot, flash encryption, or readback protection requested: refuse;
- `erase` requested without a clear target device: ask before acting;
- nRF52 DFU requested: use `ciot-nrf-dfu`, not programmer flashing.

## References

- [Firmware flash and recovery](../../../docs/workflows/firmware-flash.md)
- [ESP32](../../../docs/platforms/esp32.md)
- [nRF52 PCA10040](../../../docs/platforms/nrf52-pca10040.md)
- [Serial-port policy](../../../docs/workflows/serial-port.md)
- [Lab protection, grants, and leases](../../../docs/workflows/lab-protection.md)
