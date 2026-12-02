#!/usr/bin/env python3
"""Discover candidates and manage explicit CIOT lab state outside Git."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


ALLOWED_TARGETS = {"esp32", "nrf52-pca10040", "windows", "linux", "wsl"}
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
        return {"version": 2, "profiles": {}, "devices": {}}
    with path.open("r", encoding="utf-8") as stream:
        state = json.load(stream)
    if state.get("version") == 1 and isinstance(state.get("profiles"), dict):
        return {"version": 2, "profiles": state["profiles"], "devices": {}}
    if state.get("version") != 2 or not isinstance(state.get("profiles"), dict) or not isinstance(
        state.get("devices"), dict
    ):
        raise ValueError(f"Unsupported state schema in {path}")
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
        return [
            {
                "port": str(row.get("port", "")),
                "name": str(row.get("name", "")),
                "description": str(row.get("description", "")),
            }
            for row in rows
            if row.get("port")
        ]

    return discover_linux_ports(Path("/dev"))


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
    state["profiles"][key] = {"serial": {"port": args.port, "baud": args.baud}}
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
    }
    save_state(path, state)
    print(f"Saved confirmed device inventory entry {device_id} at {path}.")
    return 0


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
