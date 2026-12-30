# Hardware Discovery and Verification

## Goal

Build a preliminary lab map without assuming that a common USB-to-serial adapter identifies a specific board.

## Confidence levels

- `deterministic`: a device identity is verified by a stable hardware/programmer query or a successful protocol/bootloader response;
- `partial`: a safe query identified a debugger or interface, but the connected target could not be read;
- `inferred`: only a generic VID/PID, driver, device path, or device ordering is known;
- `unverified`: a probe failed or was not performed.

A deterministic mapping may be included in the preliminary map without a physical unplug/replug test. An inferred mapping must still be confirmed by the user or by a later deterministic probe before it becomes a trusted profile.

## Safe automatic stage

Run `tools/local_state.py preflight` before hardware discovery. Install or configure missing required tools before continuing. This stage must not install system software without explicit approval.

Run `tools/local_state.py inventory` to collect:

- current Windows PnP or Linux serial candidates;
- USB VID/PID and stable aliases when available;
- Nordic J-Link serial, associated port, and connected target version through `nrfjprog --ids --expand`, `--com`, and `--deviceversion`;
- an explicit confidence level;
- whether physical confirmation remains necessary.

The safe stage does not reset, boot, erase, program, update, or save a serial selection.

## Protocol verification

ESP bootloader identification is stronger than a common CH340/CP210 VID/PID inference. The `probe-esp` command requires `--allow-reset` because esptool temporarily toggles boot/reset lines. Use it only after explicit user approval for the probe, or when the board is registered. For a registered board the command applies the same checks as `check-device --operation reset`: protection, enabled state, grant, lease (`--owner`), and port identity. It reads chip identity and does not flash or erase firmware.

A successful response changes that port's confidence to `deterministic`. A busy port, timeout, or failed connection remains `unverified` or inferred; it is not reassigned automatically.

## Physical confirmation stage

For remaining inferred ports, use `tools/local_state.py watch-ports` once for the whole batch:

1. Start one observation window.
2. Ask the user to disconnect and reconnect each unidentified board in a known sequence.
3. The tool records connect/disconnect events and changed ports.
4. Present the sequence to the user and ask for confirmation.
5. Save only explicitly confirmed mappings.

Do not choose by port order, driver vendor, list position, or previous assumptions.

## Local map persistence

The real map is written outside Git. The repository stores only a placeholder template. Deterministic evidence can be imported without physical reconnection after the user accepts the inventory, while inferred entries require confirmation first.

## Cross-platform behavior

The procedure is the same on Windows and Linux. Windows uses PnP metadata; Linux uses serial nodes and stable `/dev/serial/by-id` aliases. WSL is treated as a separate Linux host and cannot inherit a Windows COM mapping automatically.
