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
from pathlib import Path
from typing import Any


USB_IDENTITIES = {
    ("1366", "1025"): ("segger-jlink", "deterministic", "segger-jlink"),
    ("1915", "520F"): ("nordic-usb-interface", "deterministic", "nrf"),
    ("1915", "521F"): ("nordic-usb-interface", "deterministic", "nrf"),
    ("1915", "C00A"): ("nordic-connectivity", "deterministic", "nrf"),
    ("10C4", "EA60"): ("silicon-labs-cp210x", "inferred", "esp-family"),
    ("1A86", "7523"): ("wch-ch340", "inferred", "esp-family"),
}

ALLOWED_TARGETS = {"esp32", "esp8266", "nrf52-pca10040", "nrf51", "nrf", "windows", "linux", "wsl"}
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
    if not path.exists():
        return {"version": 2, "profiles": {}, "devices": {}, "endpoints": {}}
    with path.open("r", encoding="utf-8") as stream:
        state = json.load(stream)
    if state.get("version") == 1 and isinstance(state.get("profiles"), dict):
        return {"version": 2, "profiles": state["profiles"], "devices": {}, "endpoints": {}}
    if state.get("version") != 2 or not isinstance(state.get("profiles"), dict) or not isinstance(
        state.get("devices"), dict
    ):
        raise ValueError(f"Unsupported state schema in {path}")
    state.setdefault("endpoints", {})
    if not isinstance(state["endpoints"], dict):
        raise ValueError(f"Unsupported endpoints schema in {path}")
    return state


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


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(state, stream, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = Path(stream.name)
    os.replace(temporary, path)
    if os.name != "nt":
        path.chmod(0o600)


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
    print(json.dumps(load_state(state_path()), indent=2, sort_keys=True))
    return 0


def get_profile(args: argparse.Namespace) -> int:
    state = load_state(state_path())
    key = profile_key(args.target, args.profile)
    value = state["profiles"].get(key)
    if value is None:
        print(f"No saved serial selection for {key}.", file=sys.stderr)
        return 2
    print(json.dumps(value, indent=2, sort_keys=True))
    return 0


def set_profile(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    key = profile_key(args.target, args.profile)
    if key in state["profiles"] and not args.replace:
        print(f"Profile {key} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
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
    state["profiles"][key] = {"serial": serial}
    save_state(path, state)
    print(f"Saved confirmed serial selection for {key} at {path}.")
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
    state["devices"][device_id] = {
        "target": args.target,
        "board": args.board,
        "description": args.description or "",
        "capabilities": capabilities,
        "enabled": args.enabled,
        "protected": False,
        "protection_reason": "",
    }
    save_state(path, state)
    print(f"Saved confirmed device inventory entry {device_id} at {path}.")
    return 0


def set_endpoint(args: argparse.Namespace) -> int:
    path = state_path()
    state = load_state(path)
    key = profile_key(args.target, args.profile)
    if args.protocol not in {"http", "mqtt"}:
        raise ValueError(f"Unsupported endpoint protocol: {args.protocol}")
    if key in state["endpoints"] and not args.replace:
        print(f"Endpoint {key} already exists. Pass --replace after explicit user reconfiguration.", file=sys.stderr)
        return 3
    endpoint: dict[str, Any] = {
        "protocol": args.protocol,
        "host": args.host,
        "path": args.path,
        "requires": args.requires,
    }
    if args.port is not None:
        endpoint["port"] = args.port
    state["endpoints"][key] = endpoint
    save_state(path, state)
    print(f"Saved confirmed endpoint {key} at {path}.")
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
    save_state(path, state)
    print(json.dumps({"bound": True, "device": device_id, "port": args.port, "usb_instance_id": identity}, sort_keys=True))
    return 0


def check_device(args: argparse.Namespace) -> int:
    state = load_state(state_path())
    device_id = validate_name(args.id, "device id")
    device = state["devices"].get(device_id)
    if device is None:
        print(f"Unknown device id: {device_id}", file=sys.stderr)
        return 2
    if not device.get("enabled", False):
        print(f"BLOCKED: device {device_id} is disabled for AI sessions.", file=sys.stderr)
        return 4
    if device.get("protected", False):
        reason = device.get("protection_reason", "") or "protected by user"
        print(f"BLOCKED: device {device_id} is protected ({reason}).", file=sys.stderr)
        return 4
    if args.port:
        matches = [port for port in discover_ports() if port_matches_path(port, args.port)]
        if not matches:
            print(f"BLOCKED: selected port {args.port} is unavailable; no fallback is allowed.", file=sys.stderr)
            return 2
        if not port_usb_identity(matches[0]):
            print(f"BLOCKED: port {args.port} has no stable USB instance identity; bind-device is required.", file=sys.stderr)
            return 4
        owner = protected_port_owner(state, matches[0])
        if owner is not None:
            owner_id, owner_device = owner
            reason = owner_device.get("protection_reason", "") or "protected by user"
            print(f"BLOCKED: port {args.port} belongs to protected device {owner_id} ({reason}).", file=sys.stderr)
            return 4
        if not device_port_matches(device, matches[0]):
            if not device.get("usb_instance_ids"):
                print(f"BLOCKED: device {device_id} is not bound to a USB instance; run bind-device first.", file=sys.stderr)
            else:
                print(f"BLOCKED: port {args.port} does not match the bound identity for {device_id}.", file=sys.stderr)
            return 4
    print(json.dumps({"allowed": True, "device": device_id, "operation": args.operation}, sort_keys=True))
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
    command = find_esptool()
    if not command:
        print("esptool is unavailable; run preflight and install/configure ESP-IDF tooling first.", file=sys.stderr)
        return 5
    result = run_command([*command, "--port", args.port, "--baud", str(args.baud), "chip-id"], 30)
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


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    subcommands = result.add_subparsers(dest="command", required=True)

    subcommands.add_parser("list-ports", help="list candidate ports without selecting one").set_defaults(handler=list_ports)
    subcommands.add_parser("list", help="show local inventory and profiles").set_defaults(handler=list_state)

    get_parser = subcommands.add_parser("get", help="read one saved profile without prompting or fallback")
    get_parser.add_argument("--target", required=True)
    get_parser.add_argument("--profile", default="runtime")
    get_parser.set_defaults(handler=get_profile)

    set_parser = subcommands.add_parser("set", help="save one explicitly confirmed profile")
    set_parser.add_argument("--target", required=True)
    set_parser.add_argument("--profile", default="runtime")
    set_parser.add_argument("--port", required=True)
    set_parser.add_argument("--baud", required=True, type=int)
    set_parser.add_argument("--protocol")
    set_parser.add_argument("--parity", choices=("none", "odd", "even"))
    set_parser.add_argument("--data-bits", type=int)
    set_parser.add_argument("--stop-bits", type=float)
    set_parser.add_argument("--server-id", type=int)
    set_parser.add_argument("--replace", action="store_true")
    set_parser.set_defaults(handler=set_profile)

    device_parser = subcommands.add_parser("set-device", help="save one explicitly confirmed lab device")
    device_parser.add_argument("--id", required=True)
    device_parser.add_argument("--target", required=True)
    device_parser.add_argument("--board", required=True)
    device_parser.add_argument("--description", default="")
    device_parser.add_argument("--capability", action="append", default=[])
    device_parser.add_argument("--enabled", action="store_true")
    device_parser.add_argument("--replace", action="store_true")
    device_parser.set_defaults(handler=set_device)

    endpoint_parser = subcommands.add_parser("set-endpoint", help="save one interface-specific network endpoint")
    endpoint_parser.add_argument("--target", required=True)
    endpoint_parser.add_argument("--profile", required=True)
    endpoint_parser.add_argument("--protocol", required=True, choices=("http", "mqtt"))
    endpoint_parser.add_argument("--host", required=True)
    endpoint_parser.add_argument("--path", default="")
    endpoint_parser.add_argument("--port", type=int)
    endpoint_parser.add_argument("--requires", default="")
    endpoint_parser.add_argument("--replace", action="store_true")
    endpoint_parser.set_defaults(handler=set_endpoint)

    protect_parser = subcommands.add_parser("protect-device", help="protect or unprotect a device from AI sessions")
    protect_parser.add_argument("--id", required=True)
    protect_parser.add_argument("--protect", action="store_true")
    protect_parser.add_argument("--unprotect", action="store_true")
    protect_parser.add_argument("--reason", default="reserved by user")
    protect_parser.add_argument("--confirm", action="store_true")
    protect_parser.set_defaults(handler=set_device_protection)

    check_parser = subcommands.add_parser("check-device", help="check whether AI may use one device")
    check_parser.add_argument("--id", required=True)
    check_parser.add_argument("--operation", required=True)
    check_parser.add_argument("--port")
    check_parser.set_defaults(handler=check_device)

    bind_parser = subcommands.add_parser("bind-device", help="bind one explicit current port USB identity to a device")
    bind_parser.add_argument("--id", required=True)
    bind_parser.add_argument("--port", required=True)
    bind_parser.set_defaults(handler=bind_device)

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
    probe.set_defaults(handler=probe_esp)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Local-state error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
