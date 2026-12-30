# Hardware Control

`tools/ciot_lab.py gpio` and `tools/ciot_lab.py restart` control a device through the CIOT API and check the effect.

```text
python tools/ciot_lab.py gpio configure --device <id> --owner <owner> --pin 4=output --pin 5=input:up
python tools/ciot_lab.py gpio set --device <id> --owner <owner> --pin 4=high
python tools/ciot_lab.py gpio read --device <id>
python tools/ciot_lab.py restart --device <id> --owner <owner>
python tools/ciot_lab.py gpio read --host
```

| Option | Meaning |
|---|---|
| `--device` | Registered board. |
| `--host` | A host program on this computer instead, by default the testbench address. Another loopback URL can be given. |
| `--transport` | `uart` (default) or `http`, for registered boards |
| `--profile` | Saved serial profile, `runtime` by default, or HTTP endpoint when the board has several |
| `--pin` | Pin number and setting. Can be repeated, up to 16 pins. |
| `--blink-ms` | Blink interval for `gpio configure` |

`gpio configure` and `gpio set` need the `gpio` grant, a lease, and only safe pins. `restart` needs the `reset` grant and a lease, and is refused for host targets, registered or not. `gpio read` is read-only. Everything is checked under the device lock before the connection is opened, and the lease is extended to cover a change.

## Evidence

| `evidence` | Meaning |
|---|---|
| `simulated` | The firmware keeps the GPIO states in memory. This is the case on Windows, Linux, and nRF52. |
| `api_reported` | An ESP board reported the state. Nobody measured the pin. |

No command gives `physical` evidence. That needs an instrument or a person.

Results use the values, exit codes, and bundle of [run evidence](run-evidence.md).

## GPIO behavior

- A new configuration replaces the whole pin list. It is refused when the firmware already uses a pin that is not declared safe.
- The configuration is not saved in the device, so a restart removes it.
- The API selects a pin by its position in the configuration. The command reads the configuration first and translates the pin number.
- On ESP boards, the state of an output is the last value that was requested, not a value read from the pin.

## Restart

An answer to the restart request proves nothing, and most boards restart without answering. The command connects again and passes only with one of these:

- the reset reason or reset count changed, and the reason is a software reset;
- the boot ROM text of an ESP chip was received after the request.

A restart for another reason, or a board that stays silent, is a `fail`. The ESP reset count starts again at each software reset, so two restarts in a row report the same status. Over HTTP the second one is then `blocked`, because the boot text is only seen on the serial port.

Host programs are refused: they start a new process that the session does not control. Use `run` again.

## Identity

Over UART, the USB identity of the port is checked. Over HTTP, an address can move to another board, so the `device_id` reported by the firmware must match the `hardware_id` recorded by `flash` or `reset`. Without both values, the command is refused. A registered host has no such number; it must report Windows or Linux as its hardware.
