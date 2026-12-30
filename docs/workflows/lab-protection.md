# Lab Protection for AI Sessions

## Purpose

Some connected devices may contain production data, require manual recovery, or simply be reserved for a person. A confirmed device must therefore be selectable as protected so agent sessions do not use it even when its port and capabilities are known.

Protection state is local user state outside Git. The repository contains only the schema and tools.

## Device states

- `enabled: true`, `protected: false`: available to an AI session for read-only operations, and for the state-changing operations in its autonomy grant;
- `protected: true`: blocked for every AI operation, including read-only mapping, monitor, reset, flash, DFU, OTA, and configuration;
- `enabled: false`: unavailable for test sessions until explicitly enabled;
- `needs_human`: set when an automatic recovery failed. Blocks every AI operation until the user checked the board and runs `clear-needs-human --id <device-id> --confirm`.

Protection is stronger than capability and autonomy. A protected device remains blocked even if its capability list includes UART, HTTP, DFU, or programming, and even if operations were granted. Replacing a device entry with `set-device --replace` keeps its protection and USB binding.

## Autonomy grants

A grant records which state-changing operations an AI session may run on one device without asking again.

| Class | Operations | Rule |
|---|---|---|
| Read-only | `map`, `monitor`, `read` | allowed on enabled, unprotected devices |
| Grantable | `configure`, `dfu`, `erase`, `flash`, `gpio`, `ota`, `recover`, `reset` | blocked until granted |
| Irreversible | `efuse`, `flash-encryption`, `readback-protection`, `secure-boot` | always blocked |

Unknown operation names are blocked. `gpio` also requires every `--pin` to be in the device's safe pin list.

Record a grant only after an explicit user request:

- `python tools/local_state.py grant-autonomy --id <device-id> --operation <operation> --confirm`
- `python tools/local_state.py grant-autonomy --id <device-id> --all --confirm`

`--all` expands to the operations grantable today; operations added later need a new grant. Remove grants with `revoke-autonomy --id <device-id>`, optionally limited by `--operation`.

Declare safe pins and the recovery method with `set-device --safe-gpio <pin> --recovery <method>`. Changing the target or board name of an entry clears its grant, safe pins, and recovery method, because they were confirmed for different hardware.

## Leases

A lease reserves one device for one session. Acquire it before the first operation, pass the same owner to `check-device`, and release it at the end:

- `python tools/local_state.py acquire-lease --id <device-id> --owner <session-name> --ttl-seconds <seconds>`
- `python tools/local_state.py release-lease --id <device-id> --owner <session-name>`

Acquiring again with the same owner renews the lease. The `flash`, `reset`, `erase`, `recover`, `restart`, `gpio configure`, and `gpio set` commands require a lease of the calling session. Another owner is refused until the lease is released or expires; an expired lease can be taken over and the previous owner is reported. Do not reuse another session's owner name.

## Exit codes

- `0`: allowed or saved;
- `1`: invalid input or unreadable state;
- `2`: unknown device, missing entry, or unavailable port;
- `3`: entry exists and `--replace` was not given;
- `4`: blocked by protection, disabled state, missing grant, unsafe pin, missing confirmation, or USB identity;
- `7`: leased by another session; retry after release or expiry.

`probe-esp` also uses `5` when esptool is missing and `6` when the probe fails.

## Commands

Protect a device explicitly:

- `python tools/local_state.py protect-device --id <device-id> --protect --reason <reason>`

List AI-available devices only:

- `python tools/local_state.py list-available`

Bind a confirmed physical port identity to a device without changing protection:

- `python tools/local_state.py bind-device --id <device-id> --port <confirmed-port>`

Binding accepts the current serial node or its canonical `/dev/serial/by-id/...` alias on Linux. It stores the PnP instance ID on Windows or the stable by-id alias on Linux; generic driver names such as `cp210x` are not stable identities. Bind both new entries and any existing entries that do not yet contain `usb_instance_ids` before a port-aware operation. The command fails without changing state when no stable identity is available.

Require an operation to be allowed before opening any transport:

- `python tools/local_state.py check-device --id <device-id> --operation <operation> --owner <session-name> --port <confirmed-port>`

Without `--port` the result reports `port_verified: false`: the operation is authorized, but the physical board was not verified.

Remove protection only after an explicit user request:

- `python tools/local_state.py protect-device --id <device-id> --unprotect --confirm`

## Shared programmer policy

A J-Link/PCA used to program a protected target must also be treated as protected while it is physically attached to that target. A skill must not substitute a different programmer or target.

## Selection policy

When several devices can satisfy a validation, prefer an enabled, unprotected device. Prefer disposable dongles over reserved gateways. Never bypass protection and never ask the same protected device to be used during an AI session unless the user explicitly asks to unprotect it first.

## Port changes

Protection follows the bound USB instance identities and logical device ID, not a COM number or Linux driver name alone. `check-device --port` blocks a selected port when it belongs to a protected device even if the caller supplied a different, unprotected logical device ID. An unbound logical device is never matched to a port, and a port with a bound device mismatch or no stable USB identity is blocked. If an operating system reassigns a protected device, bind the newly confirmed instance rather than inferring authorization.
