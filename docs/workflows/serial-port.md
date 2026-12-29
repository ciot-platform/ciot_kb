# Serial-Port State

## Policy

A serial port is local user state, not repository configuration.

- Ask for a port once when the device and profile, or the host target and profile, have no saved selection.
- Save it only after the user explicitly confirms it.
- Reuse it in later invocations and sessions.
- Never hardcode or assume a port.
- Never fall back to the first available port.
- Never infer a WSL path from a Windows `COM` name or vice versa.
- If the saved port is unavailable, stop with an actionable error.
- Replace it only when the user explicitly requests port reconfiguration.

## Suggested local locations

- Windows: the current user's local application-data directory outside the repository;
- Linux/WSL: the current user's config directory, normally under the home directory;
- do not store under the Git worktree.

Hardware profiles belong to a registered device (`--device <device-id>`), so two boards with the same target keep independent selections. Only host targets (`windows`, `linux`, `wsl`) use `--target`. A J-Link programmer is not automatically a CIOT UART profile.

## Legacy entries

Older state files stored hardware profiles and endpoints by target. They are assigned to a device automatically only when exactly one registered device has that target. Every other entry is preserved and reported by `list`; ask the user which device owns it, then run `adopt-entry --device <device-id> --section profiles --key <target>:<profile>`.

## First selection flow

1. Check for saved state for the exact device and profile.
2. If found, report or silently reuse it according to the tool's normal behavior; do not prompt again.
3. If absent, list candidates for information only.
4. Ask the user to select the port exactly once.
5. Validate that the chosen port can be addressed by the current host.
6. Persist only the confirmed selection.

## Later invocation flow

1. Load the saved selection.
2. Validate availability.
3. On failure, report the saved value and remediation. Do not enumerate-and-switch.
4. Continue only if the user explicitly requests `reconfigure port` or supplies a different confirmed port for that command.

## Cross-platform discovery requirement

The same inventory and confirmation workflow must work on Windows and Linux. Windows discovery uses current PnP/Ports data. Native Linux discovery uses serial device nodes and stable `/dev/serial/by-id` aliases when available. WSL is treated as a separate Linux environment and must report that host identity; a native Windows profile must not be copied into WSL automatically.

The discovery command may identify candidates and stable aliases, but it must never choose a port. Physical unplug/replug remains a user-performed confirmation test, and the selected candidate still requires explicit user confirmation before it is saved.

## Automatic discovery

Use the confidence-based [hardware discovery workflow](hardware-discovery.md). Exact programmer/target identities and successful bootloader responses can populate a preliminary map without unplugging. Common USB-serial adapters remain inferred until protocol verification or explicit physical confirmation.

## Security

Serial state may reveal local hardware layout. Keep real state outside Git. The versioned template must contain placeholders only.
