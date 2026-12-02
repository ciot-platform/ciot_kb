---
name: ciot-lab-setup
description: "Set up the user's local CIOT test lab inventory. Use when the user lists available devices, wants the agent to identify a board or serial port, or needs the local state file populated before hardware validation."
argument-hint: "devices=<ESP32, nRF52, ...> [identify serial ports]"
---

# CIOT Lab Setup

## Goal

Create or update the real local CIOT lab inventory and serial profiles outside Git so build, flash, run, UART, OTA, and DFU skills know what hardware is actually available.

The versioned `templates/local-state.example.json` is documentation only. Never use it as the real state file.

## Procedure

1. Check the local state with `tools/local_state.py list` and report existing entries without exposing any credentials.
2. Ask the user which physical devices are available. Capture one explicit device at a time: target, board/kit, intended role, and capabilities to test.
3. Save only user-confirmed facts. Use target values supported by the tool: `esp32`, `nrf52-pca10040`, `windows`, `linux`, or `wsl`.
4. For each device, use `tools/local_state.py set-device` with an explicit stable id and enabled capabilities.
5. Before selecting a serial port, run `tools/local_state.py list-ports`. This command only lists candidates; it must never select one.
6. Ask the user to identify/confirm the port for the exact target/profile. Prefer unplug/replug observation or the board's displayed USB identity, not guessing from ordering.
7. Ask for the port once. After explicit confirmation, save it with `tools/local_state.py set`; include the baud rate supported by the target workflow.
8. Do not replace an existing port profile unless the user explicitly asks to reconfigure it. In that case use `--replace`.
9. Confirm host-specific mappings separately. A Windows `COM` path, a Linux `/dev/...` path, and a WSL path are distinct profiles.
10. Re-read the saved state, then summarize devices, target/profile mappings, and capabilities available for validation.
11. Proceed to an environment check and targeted hardware test only after the user requests it or approves the test.

## Questions to ask once

For each board, ask for:

- target and exact board/kit;
- debugger/programmer availability;
- whether runtime UART is exposed;
- intended capabilities (flash/program, monitor, CIOT UART, HTTP, MQTT, OTA, DFU);
- the explicitly chosen serial port when serial testing is enabled.

Do not ask for broker passwords, Wi-Fi keys, private keys, tokens, or endpoint credentials. Those remain transient/local secrets and are not lab inventory.

## Safety

- No hardcoded port or automatic fallback.
- No assumption that a PCA10040 J-Link interface is the CIOT UART interface.
- No flash, recover, reset, OTA, or DFU during inventory setup.
- If a port saved earlier is unavailable, report it and request explicit reconfiguration; do not overwrite it automatically.

## References

- [Serial-port state](../../../docs/workflows/serial-port.md)
- [Capability matrix](../../../docs/capabilities.md)
- [Local-state template](../../../templates/local-state.example.json)
