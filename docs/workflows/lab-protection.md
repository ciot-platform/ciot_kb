# Lab Protection for AI Sessions

## Purpose

Some connected devices may contain production data, require manual recovery, or simply be reserved for a person. A confirmed device must therefore be selectable as protected so agent sessions do not use it even when its port and capabilities are known.

Protection state is local user state outside Git. The repository contains only the schema and tools.

## Device states

- `enabled: true`, `protected: false`: available to an AI session;
- `protected: true`: blocked for every AI operation, including read-only mapping, monitor, reset, flash, DFU, OTA, and configuration;
- `enabled: false`: unavailable for test sessions until explicitly enabled.

Protection is stronger than capability. A protected device remains blocked even if its capability list includes UART, HTTP, DFU, or programming.

## Commands

Protect a device explicitly:

- `python tools/local_state.py protect-device --id <device-id> --protect --reason <reason>`

List AI-available devices only:

- `python tools/local_state.py list-available`

Bind a confirmed physical port identity to a device without changing protection:

- `python tools/local_state.py bind-device --id <device-id> --port <confirmed-port>`

Require an operation to be allowed before opening any transport:

- `python tools/local_state.py check-device --id <device-id> --operation <operation> --port <confirmed-port>`

Remove protection only after an explicit user request:

- `python tools/local_state.py protect-device --id <device-id> --unprotect --confirm`

## Shared programmer policy

A J-Link/PCA used to program a protected target must also be treated as protected while it is physically attached to that target. A skill must not substitute a different programmer or target.

## Selection policy

When several devices can satisfy a validation, prefer an enabled, unprotected device. Prefer disposable dongles over reserved gateways. Never bypass protection and never ask the same protected device to be used during an AI session unless the user explicitly asks to unprotect it first.

## Port changes

Protection follows the bound USB instance identities and logical device ID, not a COM number alone. `check-device --port` blocks a selected port when it belongs to a protected device even if the caller supplied a different, unprotected logical device ID. A port with a bound device mismatch is also blocked. If an operating system reassigns a protected device, bind the newly confirmed instance rather than inferring authorization.
