#!/usr/bin/env python3
"""Read or explicitly update CIOT KB local serial profiles outside Git."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any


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
        return {"version": 1, "profiles": {}}
    with path.open("r", encoding="utf-8") as stream:
        state = json.load(stream)
    if state.get("version") != 1 or not isinstance(state.get("profiles"), dict):
        raise ValueError(f"Unsupported state schema in {path}")
    return state


def profile_key(target: str, profile: str) -> str:
    allowed_targets = {"esp32", "nrf52-pca10040", "windows", "linux", "wsl"}
    if target not in allowed_targets:
        raise ValueError(f"Unsupported target: {target}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", profile):
        raise ValueError(f"Invalid profile name: {profile}")
    return f"{target}:{profile}"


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
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        json.dump(state, stream, indent=2, sort_keys=True)
        stream.write("\n")
        temporary = Path(stream.name)
    os.replace(temporary, path)
    if os.name != "nt":
        path.chmod(0o600)
    print(f"Saved confirmed serial selection for {key} at {path}.")
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    subcommands = result.add_subparsers(dest="command", required=True)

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
