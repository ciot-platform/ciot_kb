#!/usr/bin/env python3
"""Discover candidates and manage explicit CIOT lab state outside Git."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


USB_IDENTITIES = {
    ("1366", "1025"): ("segger-jlink", "deterministic", "segger-jlink"),
    ("1915", "520F"): ("nordic-usb-interface", "deterministic", "nrf"),
    ("1915", "521F"): ("nordic-usb-interface", "deterministic", "nrf"),
    ("1915", "C00A"): ("nordic-connectivity", "deterministic", "nrf"),
    ("10C4", "EA60"): ("silicon-labs-cp210x", "inferred", "esp-family"),
    ("1A86", "7523"): ("wch-ch340", "inferred", "esp-family"),
}

STATE_VERSION = 3
# Another process can list the serial ports several times in a row while it holds the lock, which is slow on Windows.
LOCK_TIMEOUT_SECONDS = 60.0
MAX_LEASE_SECONDS = 86400
# Reads and replacements of the state file by several processes can collide for a moment on Windows.
SHARED_ATTEMPTS, SHARED_PAUSE_SECONDS = 20, 0.05

HOST_TARGETS = {"windows", "linux", "wsl"}
ALLOWED_TARGETS = HOST_TARGETS | {"esp32", "esp32s3", "esp8266", "nrf52-pca10040", "nrf52840-pca10059", "nrf51", "nrf"}
READ_OPERATIONS = {"map", "monitor", "read"}
GRANTABLE_OPERATIONS = {"configure", "dfu", "erase", "flash", "gpio", "ota", "recover", "reset"}
IRREVERSIBLE_OPERATIONS = {"efuse", "flash-encryption", "readback-protection", "secure-boot"}
RECOVERY_METHODS = ("esptool-uart", "jlink", "manual")
ALLOWED_CAPABILITIES = {
    "build",
    "run",
    "flash-uart",
    "program-jlink",
    "monitor",
    "ciot-uart",
    "http",
    "mqtt",
    "ota",
    "dfu",
}


def state_path() -> Path:
    override = os.environ.get("CIOT_KB_STATE_PATH")
    if override:
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "ciot-kb" / "state.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "ciot-kb" / "state.json"


def load_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(read_shared(path))
    except FileNotFoundError:
        return {"version": STATE_VERSION, "profiles": {}, "devices": {}, "endpoints": {}, "leases": {}}
    if not isinstance(state, dict) or state.get("version") not in {1, 2, STATE_VERSION}:
        raise ValueError(f"Unsupported state schema in {path}")
    if state["version"] == 1:
        state.setdefault("devices", {})
    if state["version"] < STATE_VERSION:
        state.setdefault("endpoints", {})
        state.setdefault("leases", {})
    for section in ("profiles", "devices", "endpoints", "leases"):
        if not isinstance(state.get(section), dict):
            raise ValueError(f"Unsupported {section} schema in {path}")
    if state["version"] < STATE_VERSION:
        migrate_target_entries(state)
        state["version"] = STATE_VERSION
    return state


def devices_for_target(state: dict[str, Any], target: str) -> list[str]:
    return sorted(key for key, device in state["devices"].items() if device.get("target") == target)


def migrate_target_entries(state: dict[str, Any]) -> None:
    """Move target-keyed entries to a device only when exactly one device can own them."""
    for section in ("profiles", "endpoints"):
        for key in list(state[section]):
            target, _, name = key.partition(":")
            owners = devices_for_target(state, target)
            if target in HOST_TARGETS or not name or len(owners) != 1:
                continue
            state["devices"][owners[0]].setdefault(section, {})[name] = state[section].pop(key)


def unassigned_entries(state: dict[str, Any]) -> list[str]:
    """Describe legacy hardware entries whose owning device is still unknown."""
    notes: list[str] = []
    for section in ("profiles", "endpoints"):
        for key in sorted(state[section]):
            target = key.partition(":")[0]
            if target in HOST_TARGETS:
                continue
            candidates = ", ".join(devices_for_target(state, target)) or "none registered"
            notes.append(
                f"Unassigned legacy entry {section}/{key} (candidate devices: {candidates}). "
                "Assign it with adopt-entry after the user confirms the owner."
            )
    return notes


def try_lock(descriptor: int) -> bool:
    try:
        if sys.platform == "win32":
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


def unlock(descriptor: int) -> None:
    if sys.platform == "win32":
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


@contextmanager
def state_lock(path: Path) -> Iterator[None]:
    """Serialize read-modify-write cycles; the OS drops the lock if the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as stream:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while not try_lock(stream.fileno()):
            if time.monotonic() >= deadline:
                raise OSError(f"State file {path} is locked by another process")
            time.sleep(0.05)
        try:
            yield
        finally:
            unlock(stream.fileno())


def profile_key(target: str, profile: str) -> str:
    if target not in ALLOWED_TARGETS:
        raise ValueError(f"Unsupported target: {target}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
        raise ValueError(f"Invalid profile name: {profile}")
    return f"{target}:{profile}"


def validate_name(name: str, label: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError(f"Invalid {label}: {name}")
    return name


def require_device(state: dict[str, Any], name: str) -> dict[str, Any]:
    device = state["devices"].get(validate_name(name, "device id"))
    if device is None:
        raise ValueError(f"Unknown device id: {name}")
    return device


def writable_section(state: dict[str, Any], section: str, args: argparse.Namespace) -> tuple[dict[str, Any], str, str]:
    """Return the container, key, and display label for a profile or endpoint write."""
    if args.device:
        device = require_device(state, args.device)
        name = validate_name(args.profile, "profile name")
        return device.setdefault(section, {}), name, f"{args.device}/{name}"
    key = profile_key(args.target, args.profile)
    if args.target not in HOST_TARGETS:
        raise ValueError(f"Target {args.target} can match several boards; use --device <device-id>")
    return state[section], key, key


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(state, stream, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = Path(stream.name)
    replace_file(temporary, path)
    if os.name != "nt":
        path.chmod(0o600)


def replace_file(temporary: Path, path: Path) -> None:
    """Replace atomically, retrying while a Windows reader briefly holds the file open."""
    for attempt in range(SHARED_ATTEMPTS):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == SHARED_ATTEMPTS - 1:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(SHARED_PAUSE_SECONDS)


def read_shared(path: Path) -> str:
    """Read a file, retrying while Windows refuses it because another process is replacing it."""
    for attempt in range(SHARED_ATTEMPTS):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == SHARED_ATTEMPTS - 1:
                raise
            time.sleep(SHARED_PAUSE_SECONDS)
    raise AssertionError("unreachable")


def extract_usb_id(instance_id: str) -> tuple[str, str] | tuple[None, None]:
    match = re.search(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", instance_id.upper())
    if not match:
        return None, None
    return match.group(1), match.group(2)


def classify_port(row: dict[str, str]) -> dict[str, str]:
    result = dict(row)
    vid, pid = extract_usb_id(row.get("description", ""))
    result["vid"] = vid or ""
    result["pid"] = pid or ""
    result["usb_instance_id"] = row.get("description", "") if (vid and pid) else ""
    identity = USB_IDENTITIES.get((vid or "", pid or ""))
    if identity:
        result["identity"] = identity[0]
        result["confidence"] = identity[1]
        result["candidate_target"] = identity[2]
        result["requires_physical_confirmation"] = "true" if identity[1] == "inferred" else "false"
    else:
        result["identity"] = "unknown-usb-serial"
        result["confidence"] = "inferred"
        result["candidate_target"] = "unknown"
        result["requires_physical_confirmation"] = "true"
    if "COM0COM" in row.get("description", "").upper():
        result["identity"] = "com0com-loopback"
        result["confidence"] = "deterministic"
        result["candidate_target"] = "host-loopback"
        result["requires_physical_confirmation"] = "false"
    return result


def classify_linux_port(row: dict[str, str]) -> dict[str, str]:
    result = dict(row)
    aliases = [value for value in result.get("aliases", "").split(",") if value]
    result["usb_instance_id"] = aliases[0] if aliases else ""
    description = result.get("description", "")
    result["confidence"] = "inferred"
    result["identity"] = description or "serial-node"
    result["candidate_target"] = "unknown"
    result["requires_physical_confirmation"] = "true"
    return result


def discover_ports() -> list[dict[str, str]]:
    if os.name == "nt":
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "Get-PnpDevice -Class Ports -PresentOnly | "
            r"Where-Object { $_.FriendlyName -match '\(COM\d+\)' } | "
            "ForEach-Object { $port = [regex]::Match($_.FriendlyName, 'COM\\d+').Value; "
            "[pscustomobject]@{ port=$port; name=$_.FriendlyName; description=$_.InstanceId } } | "
            "ConvertTo-Json -Compress",
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            raise ValueError(result.stderr.strip() or "Unable to enumerate Windows serial ports")
        output = result.stdout.strip()
        if not output:
            return []
        parsed = json.loads(output)
        rows = parsed if isinstance(parsed, list) else [parsed]
        return [classify_port({
            "port": str(row.get("port", "")),
            "name": str(row.get("name", "")),
            "description": str(row.get("description", "")),
        }) for row in rows if row.get("port")]

    return [classify_linux_port(row) for row in discover_linux_ports(Path("/dev"))]


def discover_linux_ports(dev_path: Path) -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    by_id = dev_path / "serial" / "by-id"
    aliases: dict[Path, list[str]] = {}
    if by_id.exists():
        for alias in by_id.iterdir():
            try:
                aliases.setdefault(alias.resolve(), []).append(str(alias))
            except OSError:
                continue

    for pattern in ("ttyUSB*", "ttyACM*"):
        for path in sorted(dev_path.glob(pattern)):
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            aliases_for_port = aliases.get(resolved, [])
            driver = "serial device"
            device_link = Path("/sys/class/tty") / path.name / "device"
            try:
                driver_target = (device_link / "driver").resolve()
                if driver_target.name:
                    driver = driver_target.name
            except OSError:
                pass
            candidates.append(
                {
                    "port": str(path),
                    "name": path.name,
                    "description": driver,
                    "aliases": ",".join(sorted(aliases_for_port)),
                    "usb_instance_id": sorted(aliases_for_port)[0] if aliases_for_port else "",
                    "wsl": "true" if "microsoft" in platform.release().lower() else "false",
                }
            )
    return candidates


def list_ports(_args: argparse.Namespace) -> int:
    print(json.dumps(discover_ports(), indent=2, sort_keys=True))
    return 0


def list_state(_args: argparse.Namespace) -> int:
    state = load_state(state_path())
    print(json.dumps(state, indent=2, sort_keys=True))
    for note in unassigned_entries(state):
        print(note, file=sys.stderr)
    return 0


def get_profile(args: argparse.Namespace) -> int:
    state = load_state(state_path())
    if args.device:
        device = require_device(state, args.device)
        label = f"{args.device}/{args.profile}"
        legacy_key = f"{device.get('target')}:{args.profile}"
        value = device.get("profiles", {}).get(args.profile)
    else:
        label = legacy_key = profile_key(args.target, args.profile)
        value = state["profiles"].get(label)
    if value is None:
        print(f"No saved serial selection for {label}.", file=sys.stderr)
        if args.device and legacy_key in state["profiles"]:
            print(f"Legacy profile {legacy_key} exists but its owner is unknown; see adopt-entry.", file=sys.stderr)
        return 2
    print(json.dumps(value, indent=2, sort_keys=True))
    return 0


def set_profile(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    profiles, key, label = writable_section(state, "profiles", args)
    if key in profiles and not args.replace:
        print(f"Profile {label} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
        return 3
    serial = {"port": args.port, "baud": args.baud}
    if args.protocol:
        serial["protocol"] = args.protocol
    if args.parity:
        serial["parity"] = args.parity
    if args.data_bits:
        serial["data_bits"] = args.data_bits
    if args.stop_bits:
        serial["stop_bits"] = args.stop_bits
    if args.server_id is not None:
        serial["server_id"] = args.server_id
    profiles[key] = {"serial": serial}
    save_state(path, state)
    print(f"Saved confirmed serial selection for {label} at {path}.")
    return 0


def adopt_entry(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    device = require_device(state, args.device)
    target, _, name = args.key.partition(":")
    if target in HOST_TARGETS or args.key not in state[args.section]:
        print(f"No unassigned legacy entry {args.section}/{args.key}.", file=sys.stderr)
        return 2
    entries = device.setdefault(args.section, {})
    if name in entries and not args.replace:
        print(f"Entry {args.device}/{name} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
        return 3
    entries[name] = state[args.section].pop(args.key)
    save_state(path, state)
    print(f"Assigned {args.section}/{args.key} to device {args.device} at {path}.")
    return 0


def set_device(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    device_id = validate_name(args.id, "device id")
    if args.target not in ALLOWED_TARGETS:
        raise ValueError(f"Unsupported target: {args.target}")
    capabilities = sorted(set(args.capability or []))
    unknown = sorted(set(capabilities) - ALLOWED_CAPABILITIES)
    if unknown:
        raise ValueError(f"Unsupported capabilities: {', '.join(unknown)}")
    if device_id in state["devices"] and not args.replace:
        print(f"Device {device_id} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
        return 3
    if any(pin < 0 for pin in args.safe_gpio or []):
        raise ValueError("Safe GPIO pins must be zero or greater")
    device = state["devices"].setdefault(device_id, {"protected": False, "protection_reason": ""})
    if (device.get("target"), device.get("board")) != (args.target, args.board):
        # Grants and pins were confirmed for the previous hardware, not for this one.
        device.update({"autonomy": {"operations": []}, "safe_gpio_pins": [], "recovery": ""})
        device.pop("hardware_id", None)
    device.update(
        {
            "target": args.target,
            "board": args.board,
            "description": args.description or "",
            "capabilities": capabilities,
            "enabled": args.enabled,
        }
    )
    if args.safe_gpio is not None:
        device["safe_gpio_pins"] = sorted(set(args.safe_gpio))
    if args.recovery is not None:
        device["recovery"] = args.recovery
    save_state(path, state)
    print(f"Saved confirmed device inventory entry {device_id} at {path}.")
    return 0


def set_endpoint(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    endpoints, key, label = writable_section(state, "endpoints", args)
    if key in endpoints and not args.replace:
        print(f"Endpoint {label} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
        return 3
    endpoint: dict[str, Any] = {
        "protocol": args.protocol,
        "host": args.host,
        "path": args.path,
        "requires": args.requires,
    }
    if args.port is not None:
        endpoint["port"] = args.port
    endpoints[key] = endpoint
    save_state(path, state)
    print(f"Saved confirmed endpoint {label} at {path}.")
    return 0


def set_device_protection(args: argparse.Namespace) -> int:
    if args.protect == args.unprotect:
        raise ValueError("Specify exactly one of --protect or --unprotect")
    path = state_path()
    state = load_state(path)
    device_id = validate_name(args.id, "device id")
    device = state["devices"].get(device_id)
    if device is None:
        raise ValueError(f"Unknown device id: {device_id}")
    if args.unprotect and not args.confirm:
        print("Unprotecting a device requires --confirm after an explicit user request.", file=sys.stderr)
        return 4
    device["protected"] = args.protect
    device["protection_reason"] = args.reason if args.protect else ""
    save_state(path, state)
    state_name = "protected" if args.protect else "unprotected"
    print(f"Device {device_id} is now {state_name} at {path}.")
    return 0


def granted_operations(device: dict[str, Any]) -> set[str]:
    return set(device.get("autonomy", {}).get("operations", [])) & GRANTABLE_OPERATIONS


def grant_autonomy(args: argparse.Namespace) -> int:
    requested = set(args.operation or [])
    if args.all == bool(requested):
        raise ValueError("Specify either --all or at least one --operation")
    if refused := sorted(requested & IRREVERSIBLE_OPERATIONS):
        print(f"BLOCKED: irreversible operations can never be granted: {', '.join(refused)}.", file=sys.stderr)
        return 4
    if unknown := sorted(requested - GRANTABLE_OPERATIONS):
        raise ValueError(f"Unsupported operations: {', '.join(unknown)}")
    if not args.confirm:
        print("Granting autonomy requires --confirm after an explicit user request.", file=sys.stderr)
        return 4
    path = state_path()
    state = load_state(path)
    device = require_device(state, args.id)
    operations = sorted(granted_operations(device) | (GRANTABLE_OPERATIONS if args.all else requested))
    device["autonomy"] = {"operations": operations, "granted_at": int(time.time())}
    save_state(path, state)
    print(json.dumps({"device": args.id, "operations": operations}, sort_keys=True))
    return 0


def revoke_autonomy(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    device = require_device(state, args.id)
    granted = granted_operations(device)
    operations = sorted(granted - set(args.operation or granted))
    device.setdefault("autonomy", {})["operations"] = operations
    save_state(path, state)
    print(json.dumps({"device": args.id, "operations": operations}, sort_keys=True))
    return 0


def usage_block(device_id: str, device: dict[str, Any]) -> str:
    """Return why AI sessions may not use the device at all, or an empty string."""
    if not device.get("enabled", False):
        return f"device {device_id} is disabled for AI sessions"
    if device.get("protected", False):
        return f"device {device_id} is protected ({device.get('protection_reason', '') or 'protected by user'})"
    if problem := device.get("needs_human"):
        return f"device {device_id} needs a person ({problem.get('reason', '')})"
    return ""


def operation_block(device_id: str, device: dict[str, Any], operation: str, pins: list[int]) -> str:
    """Return why the operation is not authorized, or an empty string."""
    if operation in IRREVERSIBLE_OPERATIONS:
        return f"operation {operation} is irreversible and is never allowed for AI sessions"
    if operation not in READ_OPERATIONS | GRANTABLE_OPERATIONS:
        known = ", ".join(sorted(READ_OPERATIONS | GRANTABLE_OPERATIONS))
        return f"unknown operation {operation} (known: {known})"
    if operation in GRANTABLE_OPERATIONS and operation not in granted_operations(device):
        return f"operation {operation} is not granted for device {device_id}"
    if operation == "gpio":
        if not pins:
            return "operation gpio requires at least one --pin"
        unsafe = sorted(set(pins) - set(device.get("safe_gpio_pins", [])))
        if unsafe:
            return f"pins not declared safe for device {device_id}: {', '.join(map(str, unsafe))}"
    return ""


def clear_needs_human(args: argparse.Namespace) -> int:
    if not args.confirm:
        print("Clearing needs_human requires --confirm after the user checked the board.", file=sys.stderr)
        return 4
    path = state_path()
    state = load_state(path)
    cleared = require_device(state, args.id).pop("needs_human", None)
    save_state(path, state)
    print(json.dumps({"cleared": cleared, "device": args.id}, sort_keys=True))
    return 0


def active_lease(state: dict[str, Any], device_id: str) -> dict[str, Any] | None:
    lease = state["leases"].get(device_id)
    return lease if lease and lease.get("expires_at", 0) > time.time() else None


def lease_conflict(device_id: str, lease: dict[str, Any]) -> str:
    remaining = int(lease["expires_at"] - time.time())
    return f"LEASED: device {device_id} is in use by {lease['owner']} for up to {remaining} s."


def acquire_lease(args: argparse.Namespace) -> int:
    owner = validate_name(args.owner, "lease owner")
    if not 1 <= args.ttl_seconds <= MAX_LEASE_SECONDS:
        raise ValueError(f"Lease duration must be between 1 and {MAX_LEASE_SECONDS} seconds")
    path = state_path()
    state = load_state(path)
    if reason := usage_block(args.id, require_device(state, args.id)):
        print(f"BLOCKED: {reason}.", file=sys.stderr)
        return 4
    current = active_lease(state, args.id)
    if current and current["owner"] != owner:
        print(lease_conflict(args.id, current), file=sys.stderr)
        return 7
    previous = state["leases"].get(args.id, {}).get("owner")
    now = int(time.time())
    lease = {"owner": owner, "acquired_at": now, "expires_at": now + args.ttl_seconds}
    state["leases"][args.id] = lease
    save_state(path, state)
    taken_over = previous if previous != owner else None
    print(json.dumps({**lease, "device": args.id, "expired_owner": taken_over}, sort_keys=True))
    return 0


def release_lease(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    require_device(state, args.id)
    current = active_lease(state, args.id)
    if current and current["owner"] != args.owner:
        print(lease_conflict(args.id, current), file=sys.stderr)
        return 7
    released = state["leases"].pop(args.id, None) is not None
    save_state(path, state)
    print(json.dumps({"device": args.id, "released": released}, sort_keys=True))
    return 0


def port_references(port: dict[str, str]) -> list[str]:
    aliases = [value for value in port.get("aliases", "").split(",") if value]
    return [port.get("port", ""), *aliases]


def normalized_port_path(value: str) -> str:
    expanded = os.path.expanduser(value)
    normalized = os.path.normcase(os.path.normpath(expanded))
    if os.sep in value or (os.altsep and os.altsep in value):
        return os.path.normcase(os.path.realpath(normalized))
    return normalized


def port_matches_path(port: dict[str, str], selected: str) -> bool:
    selected_path = normalized_port_path(selected)
    return any(normalized_port_path(value) == selected_path for value in port_references(port) if value)


def port_usb_identity(port: dict[str, str]) -> str:
    identity = port.get("usb_instance_id", "")
    if identity:
        return identity
    description = port.get("description", "")
    if extract_usb_id(description) != (None, None):
        return description
    return ""


def protected_port_owner(state: dict[str, Any], port: dict[str, str]) -> tuple[str, dict[str, Any]] | None:
    """Return the protected device bound to this exact USB instance, if any."""
    identity = port_usb_identity(port)
    if not identity:
        return None
    for device_id, device in state.get("devices", {}).items():
        identities = device.get("usb_instance_ids", [])
        if device.get("protected", False) and identity in identities:
            return device_id, device
    return None


def device_port_matches(device: dict[str, Any], port: dict[str, str]) -> bool:
    identities = device.get("usb_instance_ids", [])
    identity = port_usb_identity(port)
    return bool(identity) and bool(identities) and identity in identities


def bind_device(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    device_id = validate_name(args.id, "device id")
    device = state["devices"].get(device_id)
    if device is None:
        print(f"Unknown device id: {device_id}", file=sys.stderr)
        return 2
    matches = [port for port in discover_ports() if port_matches_path(port, args.port)]
    if not matches:
        print(f"Port {args.port} is unavailable; no identity was bound.", file=sys.stderr)
        return 2
    identity = port_usb_identity(matches[0])
    if not identity:
        print(f"Port {args.port} has no stable USB instance identity; no identity was bound.", file=sys.stderr)
        return 2
    identities = list(device.get("usb_instance_ids", []))
    if identity not in identities:
        identities.append(identity)
    device["usb_instance_ids"] = identities
    # The user may be binding a replacement board, so its chip is learned again.
    device.pop("hardware_id", None)
    save_state(path, state)
    print(json.dumps({"bound": True, "device": device_id, "port": args.port, "usb_instance_id": identity}, sort_keys=True))
    return 0


def device_refusal(
    state: dict[str, Any], device_id: str, operation: str, owner: str | None, port: str | None, pins: list[int]
) -> tuple[int, str] | None:
    """Return the exit code and reason that keep this session from the operation, or None."""
    device = state["devices"].get(validate_name(device_id, "device id"))
    if device is None:
        return 2, f"Unknown device id: {device_id}"
    if reason := usage_block(device_id, device) or operation_block(device_id, device, operation, pins):
        return 4, f"BLOCKED: {reason}."
    lease = active_lease(state, device_id)
    if lease and lease["owner"] != owner:
        return 7, lease_conflict(device_id, lease)
    if not port:
        return None
    matches = [item for item in discover_ports() if port_matches_path(item, port)]
    if not matches:
        return 2, f"BLOCKED: selected port {port} is unavailable; no fallback is allowed."
    if not port_usb_identity(matches[0]):
        return 4, f"BLOCKED: port {port} has no stable USB instance identity; bind-device is required."
    if protected := protected_port_owner(state, matches[0]):
        reason = protected[1].get("protection_reason", "") or "protected by user"
        return 4, f"BLOCKED: port {port} belongs to protected device {protected[0]} ({reason})."
    if not device.get("usb_instance_ids"):
        return 4, f"BLOCKED: device {device_id} is not bound to a USB instance; run bind-device first."
    if not device_port_matches(device, matches[0]):
        return 4, f"BLOCKED: port {port} does not match the bound identity for {device_id}."
    return None


def check_device(args: argparse.Namespace) -> int:
    state = load_state(state_path())
    if refusal := device_refusal(state, args.id, args.operation, args.owner, args.port, args.pin):
        print(refusal[1], file=sys.stderr)
        return refusal[0]
    print(json.dumps({
        "allowed": True,
        "device": args.id,
        "operation": args.operation,
        "port_verified": bool(args.port),
        "recovery": state["devices"][args.id].get("recovery", ""),
    }, sort_keys=True))
    return 0


def list_available(_args: argparse.Namespace) -> int:
    state = load_state(state_path())
    result = {
        key: value
        for key, value in state["devices"].items()
        if value.get("enabled", False) and not value.get("protected", False)
    }
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def preflight_data() -> dict[str, Any]:
    esptool = find_esptool()
    return {
        "host": {"system": platform.system(), "release": platform.release(), "wsl": "microsoft" in platform.release().lower()},
        "tools": {
            "nrfjprog": command_path("nrfjprog"),
            "jlink": command_path("JLink.exe") or command_path("JLinkExe") or command_path("JLink"),
            "esptool": esptool,
            "idf_py": find_idf_py(),
        },
    }


def nrfjprog_inventory() -> list[dict[str, str]]:
    executable = command_path("nrfjprog")
    if not executable:
        return []
    expanded = run_command([executable, "--ids", "--expand"])
    serials = re.findall(r"serial number:\s*(\d+)", expanded.stdout)
    com_result = run_command([executable, "--com"])
    version_result = run_command([executable, "--deviceversion"])
    com_map = {
        parts[0]: parts[1]
        for line in com_result.stdout.splitlines()
        if len(parts := line.split()) >= 2 and parts[0].isdigit() and parts[1].upper().startswith("COM")
    }
    version_map = {
        parts[0]: " ".join(parts[2:])
        for line in version_result.stdout.splitlines()
        if len(parts := line.split()) >= 3 and parts[0].isdigit()
    }
    return [
        {
            "programmer": "J-Link",
            "serial": serial,
            "port": com_map.get(serial, ""),
            "device": version_map.get(serial, "UNKNOWN"),
            "confidence": "deterministic" if version_map.get(serial, "UNKNOWN") != "UNKNOWN" else "partial",
            "source": "nrfjprog --ids/--com/--deviceversion",
        }
        for serial in serials
    ]


def inventory_data() -> dict[str, Any]:
    ports = discover_ports()
    nordic = nrfjprog_inventory()
    nrf_by_port = {entry["port"]: entry for entry in nordic if entry.get("port")}
    for port in ports:
        if proof := nrf_by_port.get(port["port"]):
            port["candidate_target"] = "nrf"
            port["confidence"] = proof["confidence"]
            port["requires_physical_confirmation"] = "false"
            port["proof"] = proof
    return {"preflight": preflight_data(), "ports": ports, "nrf_programmers": nordic}


def preflight(_args: argparse.Namespace) -> int:
    print(json.dumps(preflight_data(), indent=2, sort_keys=True))
    return 0


def inventory(_args: argparse.Namespace) -> int:
    print(json.dumps(inventory_data(), indent=2, sort_keys=True))
    return 0


def port_signature(port: dict[str, str]) -> str:
    return "|".join(port.get(key, "") for key in ("port", "description", "aliases"))


def watch_ports(args: argparse.Namespace) -> int:
    observed: dict[str, dict[str, str]] = {}
    events: list[dict[str, Any]] = []
    deadline = time.monotonic() + args.seconds
    initial = {port_signature(port): port for port in discover_ports()}
    previous = initial
    observed.update(initial)
    while time.monotonic() < deadline:
        time.sleep(args.interval)
        current = {port_signature(port): port for port in discover_ports()}
        for signature in sorted(current.keys() - previous.keys()):
            port = current[signature]
            events.append({"event": "connected", "port": port, "at": time.time()})
            observed[signature] = port
        for signature in sorted(previous.keys() - current.keys()):
            events.append({"event": "disconnected", "port": previous[signature], "at": time.time()})
        previous = current
    changed = sorted({str(event["port"].get("port", "")) for event in events})
    print(json.dumps({"duration_seconds": args.seconds, "events": events, "changed_ports": changed, "automatic_selection": False}, indent=2, sort_keys=True))
    return 0


def parse_esptool_chip(output: str) -> str:
    chip_patterns = (
        r"Chip type:\s+([^\r\n]+)",
        r"Detecting chip type\.\.\.\s+([^\r\n]+)",
        r"Chip is\s+([^\r\n]+)",
    )
    match = next((found for pattern in chip_patterns if (found := re.search(pattern, output, re.IGNORECASE))), None)
    return match.group(1).strip() if match else ""


def probe_esp(args: argparse.Namespace) -> int:
    if not args.allow_reset:
        print("ESP bootloader probing toggles reset/boot lines and requires --allow-reset after explicit confirmation.", file=sys.stderr)
        return 4
    state = load_state(state_path())
    # A port of an unregistered board has nothing to check yet: probing it is part of the registration.
    for port in discover_ports():
        if not port_matches_path(port, args.port):
            continue
        for device_id, device in state["devices"].items():
            if not device_port_matches(device, port):
                continue
            if refusal := device_refusal(state, device_id, "reset", args.owner, args.port, []):
                print(refusal[1], file=sys.stderr)
                return refusal[0]
    command = find_esptool()
    if not command:
        print("esptool is unavailable; run preflight and install/configure ESP-IDF tooling first.", file=sys.stderr)
        return 5
    result = run_command([*command, "--port", args.port, "--baud", str(args.baud), "chip_id"], 30)
    output = (result.stdout + "\n" + result.stderr).strip()
    chip = parse_esptool_chip(output)
    success = result.returncode == 0 and bool(chip)
    print(json.dumps({
        "port": args.port,
        "success": success,
        "chip": chip,
        "confidence": "deterministic" if success else "unverified",
        "requires_physical_confirmation": not success,
        "output": output,
    }, indent=2, sort_keys=True))
    return 0 if success else 6


def command_path(command: str) -> str:
    """Return an executable path or an empty string when it is unavailable."""
    return shutil.which(command) or ""


def find_esptool() -> list[str] | None:
    """Find an esptool command without installing or changing tools."""
    for command in ("esptool.py", "esptool"):
        executable = command_path(command)
        if executable:
            if platform.system() == "Windows" and Path(executable).suffix.lower() == ".py":
                return [sys.executable, executable]
            return [executable]
    if importlib.util.find_spec("esptool") is None:
        return None
    return [sys.executable, "-m", "esptool"]


def find_idf_py() -> str:
    """Find ESP-IDF's idf.py entry point from PATH or IDF_PATH."""
    executable = command_path("idf.py")
    if executable:
        return executable
    idf_path = os.environ.get("IDF_PATH")
    if not idf_path:
        return ""
    candidate = Path(idf_path) / "tools" / "idf.py"
    return str(candidate) if candidate.is_file() else ""


def run_command(command: list[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)


def add_scope_arguments(subparser: argparse.ArgumentParser) -> None:
    scope = subparser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--device", help="registered device id")
    scope.add_argument("--target", help="host target (windows, linux, wsl) or, for reads, a legacy entry")


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.set_defaults(writes_state=False)
    subcommands = result.add_subparsers(dest="command", required=True)

    subcommands.add_parser("list-ports", help="list candidate ports without selecting one").set_defaults(handler=list_ports)
    subcommands.add_parser("list", help="show local inventory and profiles").set_defaults(handler=list_state)

    get_parser = subcommands.add_parser("get", help="read one saved profile without prompting or fallback")
    add_scope_arguments(get_parser)
    get_parser.add_argument("--profile", default="runtime")
    get_parser.set_defaults(handler=get_profile)

    set_parser = subcommands.add_parser("set", help="save one explicitly confirmed profile")
    add_scope_arguments(set_parser)
    set_parser.add_argument("--profile", default="runtime")
    set_parser.add_argument("--port", required=True)
    set_parser.add_argument("--baud", required=True, type=int)
    set_parser.add_argument("--protocol")
    set_parser.add_argument("--parity", choices=("none", "odd", "even"))
    set_parser.add_argument("--data-bits", type=int)
    set_parser.add_argument("--stop-bits", type=float)
    set_parser.add_argument("--server-id", type=int)
    set_parser.add_argument("--replace", action="store_true")
    set_parser.set_defaults(handler=set_profile, writes_state=True)

    adopt_parser = subcommands.add_parser("adopt-entry", help="assign one legacy target entry to its confirmed device")
    adopt_parser.add_argument("--device", required=True)
    adopt_parser.add_argument("--section", required=True, choices=("profiles", "endpoints"))
    adopt_parser.add_argument("--key", required=True, help="legacy key in target:profile form")
    adopt_parser.add_argument("--replace", action="store_true")
    adopt_parser.set_defaults(handler=adopt_entry, writes_state=True)

    device_parser = subcommands.add_parser("set-device", help="save one explicitly confirmed lab device")
    device_parser.add_argument("--id", required=True)
    device_parser.add_argument("--target", required=True)
    device_parser.add_argument("--board", required=True)
    device_parser.add_argument("--description", default="")
    device_parser.add_argument("--capability", action="append", default=[])
    device_parser.add_argument("--safe-gpio", action="append", type=int, help="pin that AI sessions may drive; repeatable")
    device_parser.add_argument("--recovery", choices=RECOVERY_METHODS, help="how to restore the board after a failed update")
    device_parser.add_argument("--enabled", action="store_true")
    device_parser.add_argument("--replace", action="store_true")
    device_parser.set_defaults(handler=set_device, writes_state=True)

    endpoint_parser = subcommands.add_parser("set-endpoint", help="save one interface-specific network endpoint")
    add_scope_arguments(endpoint_parser)
    endpoint_parser.add_argument("--profile", required=True)
    endpoint_parser.add_argument("--protocol", required=True, choices=("http", "mqtt"))
    endpoint_parser.add_argument("--host", required=True)
    endpoint_parser.add_argument("--path", default="")
    endpoint_parser.add_argument("--port", type=int)
    endpoint_parser.add_argument("--requires", default="")
    endpoint_parser.add_argument("--replace", action="store_true")
    endpoint_parser.set_defaults(handler=set_endpoint, writes_state=True)

    protect_parser = subcommands.add_parser("protect-device", help="protect or unprotect a device from AI sessions")
    protect_parser.add_argument("--id", required=True)
    protect_parser.add_argument("--protect", action="store_true")
    protect_parser.add_argument("--unprotect", action="store_true")
    protect_parser.add_argument("--reason", default="reserved by user")
    protect_parser.add_argument("--confirm", action="store_true")
    protect_parser.set_defaults(handler=set_device_protection, writes_state=True)

    grant_parser = subcommands.add_parser("grant-autonomy", help="record operations AI sessions may run without asking")
    grant_parser.add_argument("--id", required=True)
    grant_parser.add_argument("--operation", action="append", help="repeatable operation name")
    grant_parser.add_argument("--all", action="store_true", help="grant every currently grantable operation")
    grant_parser.add_argument("--confirm", action="store_true")
    grant_parser.set_defaults(handler=grant_autonomy, writes_state=True)

    revoke_parser = subcommands.add_parser("revoke-autonomy", help="remove some or all granted operations")
    revoke_parser.add_argument("--id", required=True)
    revoke_parser.add_argument("--operation", action="append", help="repeatable; omit to revoke everything")
    revoke_parser.set_defaults(handler=revoke_autonomy, writes_state=True)

    clear_parser = subcommands.add_parser("clear-needs-human", help="allow a board again after a person repaired it")
    clear_parser.add_argument("--id", required=True)
    clear_parser.add_argument("--confirm", action="store_true")
    clear_parser.set_defaults(handler=clear_needs_human, writes_state=True)

    acquire_parser = subcommands.add_parser("acquire-lease", help="reserve or renew one device for one session")
    acquire_parser.add_argument("--id", required=True)
    acquire_parser.add_argument("--owner", required=True)
    acquire_parser.add_argument("--ttl-seconds", type=int, default=3600)
    acquire_parser.set_defaults(handler=acquire_lease, writes_state=True)

    release_parser = subcommands.add_parser("release-lease", help="release a device reserved by this session")
    release_parser.add_argument("--id", required=True)
    release_parser.add_argument("--owner", required=True)
    release_parser.set_defaults(handler=release_lease, writes_state=True)

    check_parser = subcommands.add_parser("check-device", help="check whether AI may use one device")
    check_parser.add_argument("--id", required=True)
    check_parser.add_argument("--operation", required=True)
    check_parser.add_argument("--port")
    check_parser.add_argument("--owner", help="lease owner of the calling session")
    check_parser.add_argument("--pin", action="append", type=int, default=[], help="repeatable; required for gpio")
    check_parser.set_defaults(handler=check_device)

    bind_parser = subcommands.add_parser("bind-device", help="bind one explicit current port USB identity to a device")
    bind_parser.add_argument("--id", required=True)
    bind_parser.add_argument("--port", required=True)
    bind_parser.set_defaults(handler=bind_device, writes_state=True)

    subcommands.add_parser("list-available", help="list enabled, unprotected devices usable by AI sessions").set_defaults(handler=list_available)
    subcommands.add_parser("preflight", help="check installed hardware tools without changing devices").set_defaults(handler=preflight)
    subcommands.add_parser("inventory", help="classify connected hardware and safe read-only evidence").set_defaults(handler=inventory)
    watch = subcommands.add_parser("watch-ports", help="record one unplug/replug window without selecting a port")
    watch.add_argument("--seconds", type=float, default=60.0)
    watch.add_argument("--interval", type=float, default=0.25)
    watch.set_defaults(handler=watch_ports)
    probe = subcommands.add_parser("probe-esp", help="probe one explicitly selected ESP bootloader port")
    probe.add_argument("--port", required=True)
    probe.add_argument("--baud", type=int, default=115200)
    probe.add_argument("--allow-reset", action="store_true")
    probe.add_argument("--owner", help="lease owner of the calling session, for a registered board")
    probe.set_defaults(handler=probe_esp)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        if args.writes_state:
            with state_lock(state_path()):
                return args.handler(args)
        return args.handler(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Local-state error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
