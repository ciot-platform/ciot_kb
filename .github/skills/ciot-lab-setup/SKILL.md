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

1. Check the local state with `tools/local_state.py list` and report existing entries without exposing credentials. If it reports unassigned legacy entries, ask which device owns each one and assign it with `adopt-entry`.
2. Run `tools/local_state.py preflight` on the current host. If nRF, J-Link, ESP-IDF, or esptool is required but unavailable, report the missing tool and obtain approval before installation. Do not install silently.
3. Run `tools/local_state.py inventory`. It must produce a preliminary map with `deterministic`, `partial`, `inferred`, or `unverified` confidence for every candidate.
4. Before any use, resolve the logical device ID and run `tools/local_state.py check-device --id <id> --operation <task>`, adding `--port <confirmed-port>` before opening a serial transport. Protected, disabled, unbound, unavailable, or mismatched devices are hard stops.
5. Offer `protect-device` for gateways, production hardware, recovery-sensitive boards, or programmer connections reserved for those boards. Prefer enabled, unprotected disposable dongles for AI validation.
6. Treat exact J-Link/PCA mapping from read-only `nrfjprog` queries as deterministic. Treat known Nordic official USB identities as deterministic hardware-interface identities, but do not claim an exact board target unless a target query proves it.
7. Treat generic CP210x, CH340, and other common converters as inferred, even when the VID/PID is familiar.
8. For an inferred ESP candidate, offer one `probe-esp --port <candidate> --allow-reset` command only after the user explicitly confirms the temporary reset/bootline toggle. A successful bootloader response is deterministic; a busy or failed port remains unverified.
9. Do not reset, erase, flash, or update during preliminary setup. The ESP probe is read-only except for the explicitly approved reset/boot transition.
10. Run one `watch-ports` window for all remaining inferred candidates. Ask the user to disconnect and reconnect the unidentified boards sequentially. The skill records all events and changes; it does not select a port by itself.
11. Present the event sequence and ask the user to confirm each board-to-port mapping. Only confirmed mappings are persisted.
12. Save device inventory with `set-device`, including the safe GPIO pins and recovery method the user confirms, and then each confirmed serial profile with `set --device <id>`.
13. Bind every confirmed serial-capable device with `bind-device` after saving its profile. Repeat this step for existing entries that lack `usb_instance_ids`; port-aware checks must fail closed until the binding exists. Refuse binding when Linux has no `/dev/serial/by-id` identity or Windows has no PnP USB instance ID.
14. Never replace existing inventory or profiles unless the user explicitly requests reconfiguration; use `--replace` only then.
15. Re-read the state and summarize deterministic, probe-verified, physically confirmed, and still-unverified entries.
16. Ask once per device which state-changing operations AI sessions may run without further confirmation, and record the answer with `grant-autonomy --confirm`. Never grant on the user's behalf. Later operations are authorized by `check-device`, not by a new question.

## Confidence policy

- `deterministic`: exact USB/programmer identity or successful bootloader/protocol response.
- `partial`: interface is known but connected target could not be verified.
- `inferred`: only common VID/PID, driver, path, or alias is known.
- `unverified`: a probe failed, was blocked, or has not run.

Do not silently upgrade an inferred entry to deterministic. Evidence must come from a tool response or explicit physical confirmation.

## Questions to ask once

For each board, ask for:

- target and exact board/kit;
- debugger/programmer availability;
- whether runtime UART is exposed;
- intended capabilities (flash/program, monitor, CIOT UART, HTTP, MQTT, OTA, DFU);
- GPIO pins that are safe to drive, and the recovery method (`esptool-uart`, `jlink`, or `manual`);
- operations to grant for autonomous use;
- the explicitly chosen serial port when serial testing is enabled.

Do not ask for broker passwords, Wi-Fi keys, private keys, tokens, or endpoint credentials. Those remain transient/local secrets and are not lab inventory.

## Safety

- No hardcoded port or automatic fallback.
- No assumption that a PCA10040 J-Link interface is the CIOT UART interface.
- No flash, recover, reset, OTA, or DFU during inventory setup.
- If a port saved earlier is unavailable, report it and request explicit reconfiguration; do not overwrite it automatically.

## References

- [Serial-port state](../../../docs/workflows/serial-port.md)
- [Lab protection, grants, and leases](../../../docs/workflows/lab-protection.md)
- [Capability matrix](../../../docs/capabilities.md)
- [Local-state template](../../../templates/local-state.example.json)
