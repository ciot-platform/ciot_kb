#!/usr/bin/env python3
"""Lab commands for AI sessions. Output is JSON."""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ciot_fixtures as fixtures  # noqa: E402
import local_state as lab  # noqa: E402
from ciot_build import DEFAULT_PROJECTS, build, local_secrets  # noqa: E402
from ciot_client import load_protocol, redact  # noqa: E402
from ciot_control import BLINK_MS, HOST_URL, control  # noqa: E402
from ciot_flash import DONGLE, ESP_TARGETS, FLASH_BAUD, PROGRAMMERS, known_good_manifest, operate  # noqa: E402
from ciot_issue import Github, IssueError, Reporter, load_plan, make_plan, make_report, parse_reference, plan_path  # noqa: E402
from ciot_protos import CompareError, compare  # noqa: E402
from ciot_run import monitor_device, run_program  # noqa: E402
from ciot_scenario import (  # noqa: E402
    SCENARIOS,
    Options,
    Services,
    load,
    run_scenario,
)

KB_ROOT = Path(__file__).resolve().parents[1]
NRF_TARGETS = {"nrf52-pca10040", DONGLE, "nrf51", "nrf"}
BUILD_TARGETS = tuple(DEFAULT_PROJECTS)
PROGRAMMING = {"flash", "erase", "reset", "recover"}
DEFAULT_PORTS = {"http": 80, "mqtt": 1883}
VERSION = re.compile(r"\d+\.\d+(?:\.\d+)*[a-z]?")
# ciot_c builds with ESP-IDF 5 only: ciot-platform/ciot_c#172.
SUPPORTED_IDF_MAJOR = "5"
EXIT_CODES = {"pass": 0, "blocked": 5, "needs_human": 5, "not_applicable": 5, "fail": 6}
MAX_RUN_SECONDS = 3600


def host_target() -> str:
    if platform.system() == "Windows":
        return "windows"
    return "wsl" if "microsoft" in platform.release().lower() else "linux"


def command_output(command: list[str], timeout: float = 20.0, **environment: str) -> str:
    """Return the output of a read-only command, or an empty string when it fails."""
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, errors="replace", check=False, timeout=timeout,
            stdin=subprocess.DEVNULL, env={**os.environ, **environment},
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (result.stdout or result.stderr).strip() if result.returncode == 0 else ""


def tool(command: list[str] | None, *version_arguments: str) -> dict[str, str]:
    if not command or not command[0]:
        return {"path": "", "version": ""}
    match = VERSION.search(command_output([*command, *version_arguments])) if version_arguments else None
    return {"path": " ".join(command), "version": match.group(0) if match else ""}


def first_path(*names: str) -> list[str] | None:
    return next(([path] for name in names if (path := lab.command_path(name))), None)


def find_jlink() -> dict[str, str]:
    """Locate J-Link Commander without starting it: it opens a session with the probe."""
    path = lab.command_path("JLinkExe")
    if not path:
        path = lab.command_path("JLink.exe")
        # The Java runtime ships an unrelated jlink.exe.
        if "segger" not in path.lower():
            path = ""
    match = re.search(r"JLink_V(\d)(\d+[a-z]?)", str(Path(path).resolve())) if path else None
    return {"path": path, "version": f"{match.group(1)}.{match.group(2)}" if match else ""}


def idf_version(path: Path) -> str:
    try:
        text = (path / "tools" / "cmake" / "version.cmake").read_text(encoding="utf-8")
    except OSError:
        return ""
    parts = [re.search(rf"IDF_VERSION_{name}\s+(\d+)", text) for name in ("MAJOR", "MINOR", "PATCH")]
    return ".".join(part.group(1) for part in parts if part)


def is_esp8266_sdk(path: Path) -> bool:
    return (path / "components" / "esp8266").is_dir()


def eim_files() -> list[Path]:
    """Installation lists written by the Espressif Installation Manager."""
    if platform.system() == "Windows":
        return [Path(os.environ.get("SystemDrive", "C:") + "\\") / "Espressif" / "tools" / "eim_idf.json"]
    return [Path.home() / ".espressif" / "tools" / "eim_idf.json"]


def idf_compilers(folder: str) -> list[str]:
    """List the ESP32 family targets whose compiler is on the PATH or in the tools folder of an installation."""
    # The Installation Manager points at the folder with the tools, and IDF_TOOLS_PATH at the one above it.
    installed = {
        path.stem
        for root in (Path(folder), Path(folder) / "tools")
        for path in root.glob("xtensa-*/*/*/bin/xtensa-*-elf-gcc*")
        if path.suffix in ("", ".exe")
    }
    names = {target: f"xtensa-{target}-elf-gcc" for target in ("esp32", "esp32s3")}
    return [target for target, name in names.items() if name in installed or lab.command_path(name)]


def find_idf(files: list[Path]) -> list[dict[str, Any]]:
    """List ESP-IDF installations. The active one, or the one selected in the manager, is first."""
    found: list[dict[str, Any]] = []
    active = os.environ.get("IDF_PATH")
    if active and (Path(active) / "tools" / "idf.py").is_file() and not is_esp8266_sdk(Path(active)):
        environment = os.environ.get("IDF_PYTHON_ENV_PATH", "")
        python = Path(environment) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        found.append({
            "path": active,
            "active": True,
            "selected": True,
            "python": str(python) if environment else "",
            "activation_script": "",
            "tools_path": os.environ.get("IDF_TOOLS_PATH") or str(Path.home() / ".espressif"),
        })
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            entries = [
                {
                    "path": item["path"],
                    "selected": item["id"] == data.get("idfSelectedId"),
                    "python": item.get("python", ""),
                    "activation_script": item.get("activationScript", ""),
                    "tools_path": item.get("idfToolsPath", ""),
                }
                for item in data["idfInstalled"]
            ]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        known = {os.path.normcase(entry["path"]) for entry in found}
        for entry in sorted(entries, key=lambda item: not item["selected"]):
            if found and not found[0]["python"] and os.path.normcase(entry["path"]) == os.path.normcase(found[0]["path"]):
                # Only IDF_PATH was set, without the rest of the environment.
                found[0].update({key: entry[key] for key in ("python", "activation_script", "tools_path")})
            if os.path.normcase(entry["path"]) in known or not (Path(entry["path"]) / "tools" / "idf.py").is_file():
                continue
            entry["selected"] = entry["selected"] and not found
            found.append(entry)
    for entry in found:
        entry["version"] = idf_version(Path(entry["path"]))
        entry["compilers"] = idf_compilers(entry["tools_path"]) if entry["tools_path"] else []
    return found


def order_idf(entries: list[dict[str, Any]], wanted: str) -> list[dict[str, Any]]:
    """Put the installation for the builds first: the wanted version, then the active one, then a supported one."""
    for entry in entries:
        entry["supported"] = entry["version"].partition(".")[0] == SUPPORTED_IDF_MAJOR
        entry["wanted"] = bool(wanted) and f"{entry['version']}.".startswith(f"{wanted}.")
    return sorted(entries, key=lambda item: (not item["wanted"], not item.get("active"), not item["supported"]))


def find_esptool(idf: list[dict[str, Any]]) -> list[str] | None:
    command = lab.find_esptool()
    if command:
        return command
    # An environment can exist without the module, so it has to answer.
    commands = ([entry["python"], "-m", "esptool"] for entry in idf if entry["python"] and Path(entry["python"]).is_file())
    return next((command for command in commands if command_output([*command, "version"])), None)


def programmers(idf: list[dict[str, Any]]) -> dict[str, list[str] | None]:
    return {"esptool": find_esptool(idf), "nrfjprog": first_path("nrfjprog"), "nrfutil": first_path("nrfutil")}


def find_esp8266_sdk() -> str:
    for name in ("ESP8266_RTOS_SDK_PATH", "IDF_PATH"):
        value = os.environ.get(name)
        if value and is_esp8266_sdk(Path(value)):
            return value
    return ""


def find_esp8266_python(sdk: str) -> list[str] | None:
    """Return a Python that has the packages of the SDK, which are older than those of ESP-IDF."""
    if not sdk:
        return None
    check = [str(Path(sdk) / "tools" / "check_python_dependencies.py"), "-r", str(Path(sdk) / "requirements.txt")]
    names = [os.environ.get("ESP8266_PYTHON", ""), lab.command_path("python3"), lab.command_path("python")]
    return next(([name] for name in names if name and command_output([name, *check], IDF_PATH=sdk)), None)


def find_nrf_sdk() -> str:
    root = os.environ.get("NRF_PATH")
    path = Path(root) / "nRF5_SDK_17" if root else None
    return str(path) if path and path.is_dir() else ""


def package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def find_tools() -> dict[str, Any]:
    wanted = os.environ.get("CIOT_IDF_VERSION", "")
    idf = order_idf(find_idf(eim_files()), wanted)
    esp8266_sdk = find_esp8266_sdk()
    return {
        "cmake": tool(first_path("cmake"), "--version"),
        "c_compiler": tool(first_path("gcc", "cc", "clang"), "-dumpfullversion"),
        "make": tool(first_path("make", "mingw32-make"), "--version"),
        "ninja": tool(first_path("ninja"), "--version"),
        "esp_idf": idf,
        "esp_idf_wanted": wanted,
        "esptool": tool(find_esptool(idf), "version"),
        "esp8266_rtos_sdk": {"path": esp8266_sdk, "version": ""},
        "esp8266_python": tool(find_esp8266_python(esp8266_sdk), "--version"),
        "xtensa_lx106_gcc": tool(first_path("xtensa-lx106-elf-gcc"), "-dumpfullversion"),
        "gnu_arm": tool(first_path("arm-none-eabi-gcc"), "-dumpfullversion"),
        "nrf5_sdk_17": {"path": find_nrf_sdk(), "version": ""},
        "nrfjprog": tool(first_path("nrfjprog"), "--version"),
        "nrfutil": tool(first_path("nrfutil"), "--version"),
        "jlink": find_jlink(),
        "python_packages": {name: package_version(name) for name in ("protobuf", "pyserial", "paho-mqtt")},
    }


def find_repo(name: str) -> dict[str, Any]:
    roots = [Path(value) for value in [os.environ.get("CIOT_PATH")] if value] + [KB_ROOT.parent]
    path = next((root / name for root in roots if (root / name / ".git").exists()), None)
    if path is None:
        return {"path": "", "branch": "", "commit": "", "dirty": None}
    git = ["git", "--no-optional-locks", "-C", str(path)]
    commit = command_output([*git, "rev-parse", "HEAD"])
    return {
        "path": str(path),
        "branch": command_output([*git, "branch", "--show-current"]),
        "commit": commit,
        "dirty": bool(command_output([*git, "status", "--porcelain"])) if commit else None,
    }


@dataclass
class Context:
    """Everything detected on this host, so that the rules below stay free of side effects."""

    host: str
    tools: dict[str, Any]
    repos: dict[str, dict[str, Any]]
    ports: list[dict[str, str]]
    ports_error: str = ""
    wifi_settings: bool = False
    owner: str | None = None
    reachable: dict[tuple[str, int], bool] = field(default_factory=dict)

    def answers(self, host: str, port: int) -> bool:
        if (host, port) not in self.reachable:
            try:
                with socket.create_connection((host, port), timeout=1.0):
                    self.reachable[host, port] = True
            except (OSError, UnicodeError):
                self.reachable[host, port] = False
        return self.reachable[host, port]


def verdict(reasons: list[str]) -> dict[str, Any]:
    return {"status": "blocked", "reasons": reasons} if reasons else {"status": "runnable"}


def missing(context: Context, **names: str) -> list[str]:
    return [f"{label} was not found" for key, label in names.items() if not context.tools[key]["path"]]


def build_reasons(target: str, context: Context) -> list[str]:
    reasons = [] if context.repos["ciot_c"]["path"] else ["the ciot_c checkout was not found (set CIOT_PATH)"]
    if target in lab.HOST_TARGETS:
        if target != context.host:
            return [f"this host is {context.host}, not {target}"]
        reasons += missing(context, cmake="CMake", c_compiler="a C compiler")
        if not context.tools["make"]["path"] and not context.tools["ninja"]["path"]:
            reasons.append("neither Make nor Ninja was found")
    elif target == "esp8266":
        reasons += missing(
            context,
            esp8266_rtos_sdk="ESP8266 RTOS SDK (ESP8266_RTOS_SDK_PATH or IDF_PATH)",
            xtensa_lx106_gcc="xtensa-lx106-elf-gcc",
            cmake="CMake",
        )
        if context.tools["esp8266_rtos_sdk"]["path"]:
            reasons += missing(context, esp8266_python="a Python with the packages of the ESP8266 SDK (ESP8266_PYTHON)")
        if context.tools["cmake"]["version"].startswith("4."):
            reasons.append("the ESP8266 SDK needs CMake 3, and the first one on the PATH is CMake 4")
        if not context.tools["make"]["path"] and not context.tools["ninja"]["path"]:
            reasons.append("neither Make nor Ninja was found")
    elif target in ESP_TARGETS:
        if not context.tools["esp_idf"]:
            return [*reasons, "ESP-IDF was not found (IDF_PATH or the Espressif Installation Manager)"]
        # Builds use the first one.
        idf = context.tools["esp_idf"][0]
        wanted = context.tools.get("esp_idf_wanted", "")
        if wanted and not idf.get("wanted"):
            versions = ", ".join(sorted(entry["version"] for entry in context.tools["esp_idf"]))
            return [*reasons, f"ESP-IDF {wanted} (CIOT_IDF_VERSION) is not installed; found {versions}"]
        if not wanted and not idf.get("supported", True):
            reasons.append(
                f"ciot_c does not build with ESP-IDF {idf['version']}; use version {SUPPORTED_IDF_MAJOR}, or select this one "
                "with CIOT_IDF_VERSION"
            )
        if not idf["python"] or not Path(idf["python"]).is_file():
            reasons.append(f"the Python environment of ESP-IDF {idf['version']} was not found; run its install or activation script")
        if target not in idf["compilers"]:
            reasons.append(f"ESP-IDF {idf['version']} has no compiler for {target}")
    else:
        reasons += missing(
            context, gnu_arm="arm-none-eabi-gcc", make="Make", nrf5_sdk_17="nRF5 SDK 17 (NRF_PATH/nRF5_SDK_17)"
        )
    return reasons


def target_report(context: Context) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for target in BUILD_TARGETS:
        result = verdict(build_reasons(target, context))
        report[target] = {"build": result, "run": result} if target in lab.HOST_TARGETS else {"build": result}
    return report


def endpoint_report(name: str, endpoint: dict[str, Any], context: Context) -> dict[str, Any]:
    protocol = endpoint.get("protocol", "")
    port = endpoint.get("port") or DEFAULT_PORTS.get(protocol, 0)
    host = endpoint.get("host", "")
    return {
        "name": name,
        "protocol": protocol,
        "host": host,
        "port": port,
        "reachable": context.answers(host, port),
        "requires": endpoint.get("requires", ""),
    }


def capability_reasons(device: dict[str, Any], *names: str) -> list[str]:
    if set(names) & set(device.get("capabilities", [])):
        return []
    return [f"capability {' or '.join(names)} is not declared for the device"]


def port_reasons(device: dict[str, Any], ports: list[dict[str, str]], state: dict[str, Any], context: Context) -> list[str]:
    """Tell why the saved port cannot be used. It also selects the J-Link of an nRF52 board."""
    if context.ports_error:
        return [f"serial ports could not be listed: {context.ports_error}"]
    if not device.get("usb_instance_ids"):
        return ["the device is not bound to a USB identity (bind-device)"]
    if not ports:
        return ["no bound USB port of the device is connected"]
    for port in ports:
        if owner := lab.protected_port_owner(state, port):
            return [f"port {port['port']} belongs to protected device {owner[0]}"]
    selected = device.get("profiles", {}).get("runtime", {}).get("serial", {}).get("port", "")
    if not selected:
        return ["no runtime serial profile is saved"]
    if not any(lab.port_matches_path(port, selected) for port in ports):
        return [f"saved runtime port {selected} is not a connected port of the device"]
    return []


def transport_report(
    device: dict[str, Any],
    port_problems: list[str],
    endpoints: list[dict[str, Any]],
    context: Context,
) -> dict[str, Any]:
    packages = context.tools["python_packages"]
    client = [] if packages["protobuf"] else ["Python package protobuf is not installed"]
    root = context.repos["ciot_c"]["path"]
    if not root or not (Path(root) / "scripts" / "ciot" / "proto" / "v2" / "msg_pb2.py").is_file():
        client.append("the Python protobufs were not found in ciot_c/scripts")

    uart = capability_reasons(device, "ciot-uart") + client + port_problems
    if not packages["pyserial"]:
        uart.append("Python package pyserial is not installed")
    report = {"uart": verdict(uart)}

    for name in ("http", "mqtt"):
        if device.get("target") in NRF_TARGETS:
            report[name] = verdict([f"{name} is not available on {device['target']}"])
            continue
        reasons = capability_reasons(device, name) + client
        if name == "mqtt" and not packages["paho-mqtt"]:
            reasons.append("Python package paho-mqtt is not installed")
        saved = [item for item in endpoints if item["protocol"] == name]
        if not saved:
            reasons.append(f"no {name} endpoint is saved for the device")
        elif not any(item["reachable"] for item in saved):
            reasons.append(f"{saved[0]['host']}:{saved[0]['port']} does not accept connections")
        report[name] = verdict(reasons)
    return report


def operation_reasons(
    device_id: str,
    device: dict[str, Any],
    operation: str,
    port_problems: list[str],
    transports: dict[str, Any],
    context: Context,
) -> list[str]:
    target = device.get("target", "")
    pins = device.get("safe_gpio_pins", [])
    if operation == "gpio" and not pins:
        reasons = ["no GPIO pin is declared safe for the device"]
        if operation not in lab.granted_operations(device):
            reasons.append(f"operation gpio is not granted for device {device_id}")
    else:
        reasons = [reason] if (reason := lab.operation_block(device_id, device, operation, pins)) else []

    if operation in PROGRAMMING:
        if target == DONGLE:
            if operation in ("erase", "recover"):
                return [f"{operation} is not available on {target}: only its USB bootloader can write it"]
            reasons += capability_reasons(device, "dfu") + missing(context, nrfutil="nrfutil")
        elif target in NRF_TARGETS:
            reasons += capability_reasons(device, "program-jlink")
            reasons += missing(context, nrfjprog="nrfjprog", jlink="J-Link software")
        elif target in ESP_TARGETS:
            reasons += capability_reasons(device, "flash-uart") + missing(context, esptool="esptool")
        reasons += port_problems
        if operation == "recover" and device.get("recovery", "") in ("", "manual"):
            reasons.append("no automatic recovery method is recorded for the device")
        if operation == "recover" and not known_good_manifest(device_id).is_file():
            reasons.append("no known-good image is saved for the device (flash --save-known-good)")
    elif operation == "monitor":
        reasons += capability_reasons(device, "monitor") + port_problems
        if not context.tools["python_packages"]["pyserial"]:
            reasons.append("Python package pyserial is not installed")
    elif operation == "map":
        reasons += transports["uart"].get("reasons", [])
    elif operation == "ota" and target not in ESP_TARGETS:
        return [f"OTA is not available on {target}"]
    elif operation == "dfu" and target not in NRF_TARGETS:
        return [f"DFU is not available on {target}"]
    else:
        if operation in ("ota", "dfu"):
            reasons += capability_reasons(device, operation)
        if all(item["status"] == "blocked" for item in transports.values()):
            reasons.append("no CIOT transport is runnable")
    return reasons


def device_report(device_id: str, device: dict[str, Any], state: dict[str, Any], context: Context) -> dict[str, Any]:
    ports = [port for port in context.ports if lab.device_port_matches(device, port)]
    lease = lab.active_lease(state, device_id)
    report = {
        "target": device.get("target", ""),
        "board": device.get("board", ""),
        "description": device.get("description", ""),
        "enabled": device.get("enabled", False),
        "protected": device.get("protected", False),
        "lease": {"owner": lease["owner"], "expires_at": lease["expires_at"]} if lease else None,
        "granted_operations": sorted(lab.granted_operations(device)),
        "safe_gpio_pins": device.get("safe_gpio_pins", []),
        "recovery": device.get("recovery", ""),
        "connected_ports": [port["port"] for port in ports],
    }
    operations = sorted(lab.READ_OPERATIONS | lab.GRANTABLE_OPERATIONS)
    refused = lab.usage_block(device_id, device)
    if not refused and lease and lease["owner"] != context.owner:
        refused = f"device {device_id} is leased by {lease['owner']}"
    if refused:
        # A device that may not be used is not contacted either.
        blocked = verdict([refused])
        report["transports"] = {name: blocked for name in ("uart", "http", "mqtt")}
        report["operations"] = {name: blocked for name in operations}
        return report

    port_problems = port_reasons(device, ports, state, context)
    endpoints = [endpoint_report(name, item, context) for name, item in sorted(device.get("endpoints", {}).items())]
    transports = transport_report(device, port_problems, endpoints, context)
    report["endpoints"] = endpoints
    report["transports"] = transports
    report["operations"] = {
        name: verdict(operation_reasons(device_id, device, name, port_problems, transports, context))
        for name in operations
    }
    return report


def resources_data(state: dict[str, Any], context: Context) -> dict[str, Any]:
    bound = {identity for device in state["devices"].values() for identity in device.get("usb_instance_ids", [])}
    fixtures = [
        endpoint_report(key.partition(":")[2], endpoint, context)
        for key, endpoint in sorted(state["endpoints"].items())
        if key.partition(":")[0] == context.host
    ]
    notes = lab.unassigned_entries(state)
    if context.ports_error:
        notes.append(f"Serial ports could not be listed: {context.ports_error}")
    if not state["devices"]:
        notes.append("No device is registered. Use the ciot-lab-setup skill with the user.")
    return {
        "host": {"target": context.host, "system": platform.system(), "release": platform.release()},
        "tools": context.tools,
        "repos": context.repos,
        "fixtures": {"network": fixtures, "wifi_settings_file": context.wifi_settings},
        "targets": target_report(context),
        "devices": {
            device_id: device_report(device_id, device, state, context)
            for device_id, device in sorted(state["devices"].items())
        },
        "unregistered_ports": [
            {key: port.get(key, "") for key in ("port", "identity", "candidate_target", "confidence")}
            for port in context.ports
            if lab.port_usb_identity(port) not in bound
        ],
        "notes": notes,
    }


def detect(owner: str | None) -> Context:
    ports: list[dict[str, str]] = []
    error = ""
    try:
        ports = lab.discover_ports()
    except (OSError, ValueError) as failure:
        error = str(failure)
    repos = {name: find_repo(name) for name in ("ciot_c", "ciot_protos")}
    ciot_c = repos["ciot_c"]["path"]
    return Context(
        host=host_target(),
        tools=find_tools(),
        repos=repos,
        ports=ports,
        ports_error=error,
        wifi_settings=bool(ciot_c) and fixtures.wifi_credentials(Path(ciot_c)) is not None,
        owner=owner,
    )


def resources(args: argparse.Namespace) -> int:
    state = lab.load_state(lab.state_path())
    print(json.dumps(redact("", resources_data(state, detect(args.owner))), indent=2, sort_keys=True))
    return 0


def report_result(result: dict[str, Any]) -> int:
    print(json.dumps(result, indent=2, sort_keys=True))
    return EXIT_CODES[result["result"]]


def build_target(args: argparse.Namespace) -> int:
    context = Context(host_target(), find_tools(), {"ciot_c": find_repo("ciot_c")}, ports=[])
    if reasons := build_reasons(args.target, context):
        return report_result({"result": "blocked", "reasons": reasons, "target": args.target})
    project = args.project or DEFAULT_PROJECTS[args.target]
    return report_result(build(args.target, project, args.sdkconfig, context.tools, lambda: find_repo("ciot_c")))


def ciot_c_path() -> Path:
    path = find_repo("ciot_c")["path"]
    if not path:
        raise ValueError("the ciot_c checkout was not found (set CIOT_PATH)")
    return Path(path)


def run_host(args: argparse.Namespace) -> int:
    target = host_target()
    manifest = args.manifest or lab.state_path().parent / "builds" / target / "manifest.json"
    known = local_secrets(ciot_c_path())
    return report_result(run_program(target, args.program, manifest, args.seconds, args.expect, known))


def monitor(args: argparse.Namespace) -> int:
    source = ciot_c_path()
    protocol = load_protocol(str(source / "scripts"))
    known = local_secrets(source)
    return report_result(
        monitor_device(args.device, args.owner, args.profile, args.seconds, args.expect, known, protocol)
    )


def board_operation(args: argparse.Namespace) -> int:
    options: dict[str, Any] = {}
    target = lab.load_state(lab.state_path())["devices"].get(args.device, {}).get("target", "")
    if args.command == "flash":
        options["manifest_path"] = args.manifest or lab.state_path().parent / "builds" / target / "manifest.json"
        options["keep"] = args.save_known_good
    if args.command != "reset":
        options["baud"] = args.baud
    if args.command in ("flash", "recover"):
        options["kind"] = args.transport
    if args.command == "recover" or options.get("keep") or target == DONGLE:
        options["protocol"] = load_protocol(str(ciot_c_path() / "scripts"))
    source = find_repo("ciot_c")["path"]
    known = local_secrets(Path(source)) if source else []
    tools = programmers(find_idf(eim_files()))
    return report_result(operate(args.command, args.device, args.owner, args.profile, tools, known, **options))


def api_control(args: argparse.Namespace) -> int:
    source = ciot_c_path()
    protocol = load_protocol(str(source / "scripts"))
    entries = getattr(args, "pin", [])
    pins = dict(entries)
    if len(pins) != len(entries):
        raise ValueError("each pin can be given only once")
    options = {"blink_ms": args.blink_ms} if args.action == "configure" else {}
    return report_result(
        control(
            args.action, args.device, args.owner, protocol, local_secrets(source), pins,
            args.transport, args.profile, getattr(args, "url", HOST_URL), **options,
        )
    )


def pin_number(value: str) -> int:
    if not re.fullmatch(r"\d{1,3}", value):
        raise argparse.ArgumentTypeError(f"invalid pin number: {value}")
    return int(value)


def pin_config(value: str) -> tuple[int, tuple[str, str]]:
    number, _, setting = value.partition("=")
    mode, _, pull = setting.partition(":")
    if mode not in ("input", "output") or pull not in ("", "up", "down"):
        raise argparse.ArgumentTypeError(f"expected PIN=input|output[:up|down], not {value}")
    return pin_number(number), (mode, pull or "disabled")


def pin_state(value: str) -> tuple[int, str]:
    number, _, state = value.partition("=")
    if state not in ("low", "high", "blinking"):
        raise argparse.ArgumentTypeError(f"expected PIN=low|high|blinking, not {value}")
    return pin_number(number), state


def scenario_services(source: Path, protocol: Any) -> Services:
    context = Context(host_target(), find_tools(), {"ciot_c": find_repo("ciot_c")}, ports=[])
    known = local_secrets(source)
    tools = programmers(context.tools["esp_idf"])

    def repository() -> dict[str, Any]:
        return find_repo("ciot_c")

    def program(operation: str, device_id: str, owner: str, profile: str, manifest: Path) -> dict[str, Any]:
        options: dict[str, Any] = {"manifest_path": manifest} if operation == "flash" else {}
        return operate(operation, device_id, owner, profile, tools, known, protocol, **options)

    def program_reasons(target: str) -> list[str]:
        name = PROGRAMMERS[target]
        return [] if tools[name] else [f"{name} was not found"]

    return Services(
        protocol=protocol,
        known=known,
        build=lambda target, project, seconds, config: build(target, project, config, context.tools, repository, seconds),
        build_reasons=lambda target: build_reasons(target, context),
        program_reasons=program_reasons,
        operate=program,
        repository=repository,
        wifi=lambda: fixtures.wifi_credentials(source),
    )


def scenario(args: argparse.Namespace) -> int:
    source = ciot_c_path()
    protocol = load_protocol(str(source / "scripts"))
    names = getattr(args, "name", []) or sorted(path.stem for path in SCENARIOS.glob("*.json"))
    # Everything is checked first, so a mistake in the last file is found before the first one runs.
    loaded = [load(SCENARIOS / f"{lab.validate_name(name, 'scenario name')}.json", protocol) for name in names]
    if args.suite:
        loaded = [item for item in loaded if item["suite"] == args.suite]
        if not loaded:
            raise ValueError(f"no scenario belongs to the suite {args.suite}")
    if args.action == "list":
        fields = ("name", "suite", "covers", "targets", "known_issues", "inputs")
        print(json.dumps([{key: item[key] for key in fields if key in item} for item in loaded], indent=2))
        return 0
    if not args.name and not args.suite:
        raise ValueError("name the scenarios to run, or select a suite with --suite")
    target = host_target()
    if args.device:
        if not args.owner:
            raise ValueError("--owner is required with --device")
        device = lab.load_state(lab.state_path())["devices"].get(args.device)
        if device is None:
            raise ValueError(f"unknown device id: {args.device}")
        target = device["target"]
    inputs = dict(args.input)
    if unknown := set(inputs) - {name for item in loaded for name in item.get("inputs", {})}:
        raise ValueError(f"no selected scenario has the input {', '.join(sorted(unknown))}")
    options = Options(
        target, args.device, args.owner or "", args.transport, args.profile, args.bind, inputs, args.reuse_build
    )
    services = scenario_services(source, protocol)
    results: list[dict[str, Any]] = []
    for item in loaded:
        results.append(run_scenario(item, options, services))
        if "interrupted" in " ".join(results[-1].get("reasons", [])):
            break
    found = {result["result"] for result in results}
    overall = next(name for name in ("fail", "blocked", "pass", "not_applicable") if name in found)
    if len(results) == 1:
        return report_result(results[0])
    return report_result({"result": overall, "scenarios": results})


def issue(args: argparse.Namespace) -> int:
    repository, number = parse_reference(args.issue)
    source = ciot_c_path()
    github = Github()
    try:
        if args.action == "plan":
            commit = command_output(["git", "-C", str(source), "rev-parse", "--verify", "--end-of-options", f"{args.commit}^{{commit}}"])
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                raise ValueError(f"{args.commit} is not a commit of {source}")
            kb_commit = command_output(["git", "-C", str(KB_ROOT), "rev-parse", "HEAD"])
            print(json.dumps(make_plan(github, repository, number, commit, kb_commit), indent=2))
            return 0
        protocol = load_protocol(str(source / "scripts"))
        scenarios = {path.stem: load(path, protocol) for path in SCENARIOS.glob("*.json")}
        plan = load_plan(plan_path(repository, number), args.issue, scenarios)
        protos = find_repo("ciot_protos")["path"]
        reporter = Reporter(
            github, plan, scenarios, lab.state_path().parent / "runs", local_secrets(source),
            (lambda commit, branch: compare_protos(source, commit, Path(protos), branch)) if protos else None,
        )
        return report_result(make_report(reporter, args.publish))
    except IssueError as error:
        return report_result({"result": "blocked", "reasons": [str(error)]})


def compare_protos(source: Path, commit: str, protos: Path, branch: str) -> list[str]:
    """Use the published branch: the checkout can be on another one, or have local changes."""
    git = ["git", "-C", str(protos)]
    subprocess.run([*git, "fetch", "--quiet", "origin"], stdin=subprocess.DEVNULL, capture_output=True, check=False, timeout=60)
    found = command_output([*git, "rev-parse", "--verify", "--quiet", "--end-of-options", f"origin/{branch}^{{commit}}"])
    if not found:
        raise CompareError(f"ciot_protos has no branch {branch}")
    return compare(source, commit, protos, found.splitlines()[-1])


def scenario_input(value: str) -> tuple[str, str]:
    name, separator, text = value.partition("=")
    if not separator or not name or not text:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, not {value}")
    return name, text


def fixture(args: argparse.Namespace) -> int:
    try:
        if args.action == "start":
            found = [fixtures.start(args.kind, args.owner, args.bind, args.port, args.seconds, args.file)]
        elif args.action == "status":
            found = fixtures.status(args.id)
        elif args.action == "set":
            faults = {} if args.clear_faults else dict(args.fault) or None
            if faults is None and args.online is None:
                raise ValueError("nothing to set: use --fault, --clear-faults, --pause, or --resume")
            found = [fixtures.change(args.id, args.owner, args.online, faults)]
        else:
            found = [fixtures.stop(args.id, args.owner)]
    except (fixtures.FixtureError, OSError, ValueError) as error:
        return report_result({"result": "blocked", "reasons": [str(error)]})
    reasons = [f"{item['id']} is {item['health']}" for item in found if item.get("health") in ("lost", "failed")]
    return report_result({"result": "fail" if reasons else "pass", "reasons": reasons, "fixtures": found})


def fault(value: str) -> tuple[str, Any]:
    name, _, setting = value.partition("=")
    limits: dict[str, tuple[Any, int, int]] = {
        "delay": (float, 0, 600),
        "status": (int, 200, 599),
        "count": (int, 1, 1000000),
    }
    if name in ("drop", "truncate", "mute", "hold") and not setting:
        return name, True
    if name == "stall" and setting:
        return name, setting
    if name not in limits:
        raise argparse.ArgumentTypeError(f"unknown fault: {value}")
    kind, low, high = limits[name]
    try:
        number = kind(setting)
    except ValueError:
        number = -1
    if not low <= number <= high:
        raise argparse.ArgumentTypeError(f"{name} needs a value from {low} to {high}")
    return name, number


def duration(value: str) -> float:
    seconds = float(value)
    if not 0 < seconds <= MAX_RUN_SECONDS:
        raise argparse.ArgumentTypeError(f"must be above 0 and at most {MAX_RUN_SECONDS}")
    return seconds


def pattern(value: str) -> str:
    try:
        re.compile(value)
    except re.error as error:
        raise argparse.ArgumentTypeError(f"invalid regular expression: {error}") from error
    return value


def add_run_arguments(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument("--seconds", type=duration, default=10.0, help="maximum duration")
    subparser.add_argument(
        "--expect", type=pattern, action="append", default=[], help="regular expression that a log line must match; repeatable"
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    subcommands = result.add_subparsers(dest="command", required=True)
    report = subcommands.add_parser("resources", help="report what this host can build, reach, and operate")
    report.add_argument("--owner", help="lease owner of the calling session")
    report.set_defaults(handler=resources)
    builder = subcommands.add_parser("build", help="build one ciot_c target and write an artifact manifest")
    builder.add_argument("--target", required=True, choices=BUILD_TARGETS)
    builder.add_argument("--project", help="project folder inside ciot_c; the default is the target's example")
    builder.add_argument("--sdkconfig", help="ESP configuration file inside ciot_c; see docs/workflows/firmware-build.md")
    builder.set_defaults(handler=build_target)
    runner = subcommands.add_parser("run", help="run one built host program and keep the evidence")
    runner.add_argument("--program", required=True, help="name of a program in the build manifest")
    runner.add_argument("--manifest", type=Path, help="build manifest; the default is the last build for this host")
    add_run_arguments(runner)
    runner.set_defaults(handler=run_host)
    watcher = subcommands.add_parser("monitor", help="record the serial output of one registered board")
    watcher.add_argument("--device", required=True)
    watcher.add_argument("--owner", help="lease owner of the calling session")
    watcher.add_argument("--profile", default="runtime", help="saved serial profile")
    add_run_arguments(watcher)
    watcher.set_defaults(handler=monitor)
    for name, text in (
        ("flash", "write a built image to one registered board"),
        ("reset", "restart one registered board"),
        ("erase", "erase the whole flash of one registered board"),
        ("recover", "erase one registered board and write its known-good image"),
    ):
        operator = subcommands.add_parser(name, help=text)
        operator.add_argument("--device", required=True)
        operator.add_argument("--owner", required=True, help="owner of the active lease")
        operator.add_argument("--profile", default="runtime", help="saved serial profile")
        if name != "reset":
            operator.add_argument("--baud", type=int, default=FLASH_BAUD, help="programming speed of ESP boards")
        if name in ("flash", "recover"):
            operator.add_argument(
                "--transport", choices=("uart", "http"), default="uart", help="how the Core is asked whether the firmware works"
            )
        if name == "flash":
            operator.add_argument("--manifest", type=Path, help="build manifest; the default is the last example build")
            operator.add_argument(
                "--save-known-good", action="store_true", help="keep the image for recover, if the Core answers"
            )
        operator.set_defaults(handler=board_operation)
    add_control_commands(subcommands)
    add_fixture_commands(subcommands.add_parser("fixture", help="control local HTTP and MQTT test peers"))
    add_scenario_commands(subcommands.add_parser("scenario", help="check and run the scenarios of this repository"))
    issues = subcommands.add_parser("issue", help="match an issue checklist with recorded evidence").add_subparsers(
        dest="action", required=True
    )
    planner = issues.add_parser("plan", help="read the checklist and write the plan file to fill in")
    planner.add_argument("--commit", default="HEAD", help="ciot_c commit under validation")
    reporter = issues.add_parser("report", help="evaluate the plan; nothing is published without --publish")
    reporter.add_argument("--publish", action="store_true", help="write the report and new defects to GitHub")
    for subparser in (planner, reporter):
        subparser.add_argument("--issue", required=True, metavar="OWNER/REPOSITORY#NUMBER")
        subparser.set_defaults(handler=issue)
    return result


def add_scenario_commands(group: argparse.ArgumentParser) -> None:
    group.set_defaults(handler=scenario)
    actions = group.add_subparsers(dest="action", required=True)
    lister = actions.add_parser("list", help="check every scenario file and list what it covers")
    lister.add_argument("--suite")
    runner = actions.add_parser("run", help="run scenarios on this host, or on one registered board")
    runner.add_argument("name", nargs="*")
    runner.add_argument("--suite", help="run every scenario of one suite")
    runner.add_argument("--device", help="registered board; the default is a host program")
    runner.add_argument("--owner", help="lease owner; an existing lease is kept, a new one is released at the end")
    runner.add_argument("--transport", choices=("uart", "http"), default="uart", help="for registered boards")
    runner.add_argument("--profile", help="saved serial or endpoint profile")
    runner.add_argument("--bind", default=fixtures.LOOPBACK, help="IPv4 address of this host that the target can reach")
    runner.add_argument("--input", type=scenario_input, action="append", default=[], metavar="NAME=VALUE")
    runner.add_argument(
        "--reuse-build", action="store_true", help="skip the build, and the flash, when the same clean commit is already there"
    )


def add_control_commands(subcommands: Any) -> None:
    actions = subcommands.add_parser("gpio", help="configure, set, and read GPIO through the CIOT API").add_subparsers(
        dest="action", required=True
    )
    configure = actions.add_parser("configure", help="replace the GPIO configuration")
    configure.add_argument(
        "--pin", type=pin_config, action="append", required=True, help="PIN=input|output[:up|down]; repeatable"
    )
    configure.add_argument("--blink-ms", type=int, choices=range(10, 60001), default=BLINK_MS, metavar="MS")
    setter = actions.add_parser("set", help="change output pins")
    setter.add_argument("--pin", type=pin_state, action="append", required=True, help="PIN=low|high|blinking; repeatable")
    reader = actions.add_parser("read", help="read every configured pin")
    restarter = subcommands.add_parser("restart", help="restart one registered board through SYS and require proof")
    restarter.set_defaults(action="restart")
    for subparser in (configure, setter, reader, restarter):
        if subparser is restarter:
            subparser.add_argument("--device", required=True)
        else:
            where = subparser.add_mutually_exclusive_group(required=True)
            where.add_argument("--device")
            where.add_argument(
                "--host", dest="url", nargs="?", const=HOST_URL, default=HOST_URL, metavar="URL",
                help=f"use a host program on this computer, by default at {HOST_URL}",
            )
        subparser.add_argument("--owner", help="owner of the active lease")
        subparser.add_argument("--transport", choices=("uart", "http"), default="uart", help="for registered boards")
        subparser.add_argument("--profile", help="saved serial or endpoint profile")
        subparser.set_defaults(handler=api_control)


def add_fixture_commands(group: argparse.ArgumentParser) -> None:
    group.set_defaults(handler=fixture)
    actions = group.add_subparsers(dest="action", required=True)
    starter = actions.add_parser("start")
    starter.add_argument("kind", choices=tuple(fixtures.FAULTS))
    starter.add_argument("--owner", required=True, help="session that may change and stop the fixture")
    starter.add_argument("--bind", default=fixtures.LOOPBACK, help="IPv4 address of the test interface")
    starter.add_argument("--port", type=int, default=0, help="0 selects a free port")
    starter.add_argument("--seconds", type=duration, default=1800.0, help="the fixture ends by itself after this time")
    starter.add_argument("--file", type=Path, action="append", default=[], help="file served by an http fixture; repeatable")
    reader = actions.add_parser("status")
    reader.add_argument("--id")
    setter = actions.add_parser("set")
    faults = setter.add_mutually_exclusive_group()
    faults.add_argument(
        "--fault",
        type=fault,
        action="append",
        default=[],
        help="http: delay=SECONDS, status=CODE, truncate, drop, count=REQUESTS; mqtt: mute, hold; repeatable",
    )
    faults.add_argument("--clear-faults", action="store_true")
    network = setter.add_mutually_exclusive_group()
    network.add_argument("--pause", dest="online", action="store_false", default=None, help="close the port and connections")
    network.add_argument("--resume", dest="online", action="store_true", default=None, help="listen on the same port again")
    stopper = actions.add_parser("stop")
    for subparser in (setter, stopper):
        subparser.add_argument("--id", required=True)
        subparser.add_argument("--owner", required=True)


def main() -> int:
    args = parser().parse_args()
    try:
        return args.handler(args)
    except (OSError, ValueError) as error:
        print(f"Lab error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
