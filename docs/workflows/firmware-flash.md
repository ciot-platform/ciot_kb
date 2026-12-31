# Firmware Flash and Recovery

`tools/ciot_lab.py` programs, resets, erases, and recovers one registered board. Every command checks the device first and keeps an evidence bundle.

```text
python tools/ciot_lab.py flash --device <id> --owner <owner> --manifest <path>
python tools/ciot_lab.py flash --device <id> --owner <owner> --manifest <path> --save-known-good
python tools/ciot_lab.py reset --device <id> --owner <owner>
python tools/ciot_lab.py erase --device <id> --owner <owner>
python tools/ciot_lab.py recover --device <id> --owner <owner>
```

| Option | Meaning |
|---|---|
| `--device` | Registered device ID. The port comes from its saved profile. |
| `--owner` | Owner of the active lease. It is required, and the lease is extended to cover the operation. |
| `--profile` | Saved serial profile, `runtime` by default |
| `--manifest` | Manifest written by the [build command](firmware-build.md). The default is the last build of the example for the target. |
| `--save-known-good` | Keep the image for `recover`, after the board proved that it works |
| `--transport` | How `recover` and `--save-known-good` check the firmware: `uart`, the default, or `http` through the saved endpoint of the device |
| `--baud` | Programming speed of ESP boards, 460800 by default |

ESP boards are programmed with esptool over the saved port, and nRF52 with `nrfjprog` through the J-Link that owns the saved port. The [nRF52840 dongle](../platforms/nrf52840-pca10059.md) is written with `nrfutil` through its USB bootloader, and cannot be erased or recovered.

## Checks before writing

1. The device is enabled, unprotected, and not waiting for a person.
2. The operation is granted, and the session holds the lease.
3. The saved port is connected and has the USB identity of the device.
4. The image passed its build, is for the target of the device, and still has the SHA-256 of the manifest.
5. The connected chip is the expected type.
6. The board is the one seen before. A USB identity can belong to the socket or the programmer instead of the board, so the first operation records the MAC address of an ESP or the device number of an nRF52. After replacing a board, the user runs `bind-device` again.

Steps 5 and 6 reset the board, because an ESP chip identifies itself only in its bootloader.

## Result

| `result` | Exit code | Meaning |
|---|---|---|
| `pass` | 0 | The operation succeeded. Written flash was compared with the image. |
| `blocked` | 5 | A check refused the operation, or a tool is missing. Nothing was written, unless the reason says that the operation was interrupted. |
| `fail` | 6 | The programmer failed, or the firmware did not prove that it works |

A `pass` of `flash` does not mean that the firmware runs. Use `monitor` or a CIOT request for that.

## Recovery

`recover` erases the whole flash, writes the known-good image, and waits for the board to work again. Saved configuration is lost.

- The board must have a recovery method: `esptool-uart` for ESP, `jlink` for nRF52. It is set with `set-device --recovery`.
- The board works when its Core answers info requests for five seconds without a crash. `--save-known-good` uses the same test, so use the testbench image, which always answers on UART 0.
- A board without UART 0 needs `--transport http` and the [network build](scenarios.md#board-without-uart-0) of the testbench. The answer must come from the board that was written. That image contains the network password, and the copy stays in the local state folder.
- If recovery fails or is interrupted after the erase began, the device is marked `needs_human` and every later operation is refused, including reads. After checking the board, the user runs `python tools/local_state.py clear-needs-human --id <id> --confirm`. An AI session must not run it on its own initiative.

## What cannot be done

No command changes eFuses, secure boot, flash encryption, or readback protection:

- An ESP image is refused when its configuration enables an option that writes eFuses at the first start. The manifest lists these in `irreversible`.
- An nRF52 image is refused when it contains the readback protection word.
- An nRF52 that is already protected is not unlocked, because `nrfjprog --recover` also removes the protection.
- esptool refuses to erase or overwrite chips with active security features, and is never told to ignore that.

These checks do not read the source: firmware can still contain code that writes eFuses. Review such changes before flashing them.

## Limitations

- On an ESP32, an ESP32-S3, and an ESP8266, a known-good image was saved, firmware that hangs on purpose was written, and `recover` brought the board back. `nrfjprog` was tested only with a simulated programmer.
