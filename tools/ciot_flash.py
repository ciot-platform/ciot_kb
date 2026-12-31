"""Program, reset, erase, and recover registered boards."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_state as lab  # noqa: E402
from ciot_build import sha256  # noqa: E402
from ciot_client import CiotClient, ClientError, HttpTransport, Redactor, Transport, TransportError, UartTransport  # noqa: E402
from ciot_run import BOOT_LOOP, Run, refused  # noqa: E402

ESP_TARGETS = {"esp32", "esp32s3", "esp8266"}
RECOVERY = {"esptool-uart": ESP_TARGETS, "jlink": {"nrf52-pca10040"}}
FLASH_BAUD = 460800
IDENTIFY_SECONDS, ERASE_SECONDS, WRITE_SECONDS, HEALTH_SECONDS = 60, 300, 600, 20
# Over HTTP, the board has to join its network first.
NETWORK_HEALTH_SECONDS = 60
STABLE_SECONDS = 5
# nrfjprog writes one image per call: the SoftDevice and the application. esptool writes all of them at once.
MAX_NRF_IMAGES = 2
# The lease must not end while a board is being written. This covers the slowest recovery: three identification
# steps and a reset, the erase, the writes, the health check, and time to open and close the port.
OPERATION_SECONDS = 4 * IDENTIFY_SECONDS + ERASE_SECONDS + MAX_NRF_IMAGES * WRITE_SECONDS + NETWORK_HEALTH_SECONDS + 120
# nRF52 UICR word that enables readback protection.
APPROTECT = range(0x10001208, 0x1000120C)
# nRF52 FICR words with the unique number of the chip.
NRF_DEVICE_ID = 0x10000060

Execute = Callable[[str, list[str], float], str]


class Refused(Exception):
    """The operation was not authorized or has no usable input."""


class Failed(Exception):
    """The board was accessed and the operation did not succeed."""


def known_good_manifest(device_id: str) -> Path:
    return lab.state_path().parent / "known-good" / lab.validate_name(device_id, "device id") / "manifest.json"


def authorize(operation: str, device_id: str, owner: str, profile: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the device and its serial profile, and extend the lease over the operation."""
    path = lab.state_path()
    with lab.state_lock(path):
        state = lab.load_state(path)
        device = state["devices"].get(device_id, {})
        serial = device.get("profiles", {}).get(profile, {}).get("serial", {})
        if refusal := lab.device_refusal(state, device_id, operation, owner, serial.get("port"), []):
            raise Refused(refusal[1])
        if not serial.get("port"):
            raise Refused(f"device {device_id} has no saved serial profile {profile}")
        if not any(device["target"] in targets for targets in RECOVERY.values()):
            raise Refused(f"target {device['target']} cannot be programmed by this command")
        lease = lab.active_lease(state, device_id)
        if not lease or lease["owner"] != owner:
            raise Refused(f"device {device_id} is not leased by {owner}; run acquire-lease first")
        lease["expires_at"] = max(lease["expires_at"], int(time.time()) + OPERATION_SECONDS)
        lab.save_state(path, state)
    return device, serial


def check_hardware(device_id: str, hardware_id: str) -> None:
    """Compare the board with the one seen before: a USB identity can belong to the socket, not to the board."""
    path = lab.state_path()
    with lab.state_lock(path):
        state = lab.load_state(path)
        for other, entry in state["devices"].items():
            if other != device_id and entry.get("hardware_id") == hardware_id:
                raise Refused(f"the connected board is device {other}, not {device_id}")
        device = state["devices"][device_id]
        if device.get("hardware_id", hardware_id) != hardware_id:
            raise Refused(f"the connected board is not the one known as {device_id}; run bind-device after a replacement")
        if "hardware_id" not in device:
            device["hardware_id"] = hardware_id
            lab.save_state(path, state)


def set_needs_human(device_id: str, reason: str) -> None:
    """Keep every session away from the device, or allow it again when there is no reason."""
    path = lab.state_path()
    with lab.state_lock(path):
        state = lab.load_state(path)
        state["devices"][device_id].pop("needs_human", None)
        if reason:
            state["devices"][device_id]["needs_human"] = {"reason": reason, "at": int(time.time())}
        lab.save_state(path, state)


def hex_ranges(path: Path) -> Iterator[range]:
    base = 0
    for line in path.read_text(encoding="ascii").splitlines():
        if not line.startswith(":"):
            continue
        count, offset, kind = int(line[1:3], 16), int(line[3:7], 16), int(line[7:9], 16)
        if kind == 0:
            yield range(base + offset, base + offset + count)
        elif kind in (2, 4):
            base = int(line[9:13], 16) << (4 if kind == 2 else 16)


def stage_image(manifest_path: Path, target: str, folder: Path) -> dict[str, Any]:
    """Copy the image that the manifest describes, so that a later build cannot change it meanwhile."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(f"no image was found at {manifest_path}") from None
    if manifest.get("result") != "pass":
        raise Refused(f"{manifest_path} is not a passed build")
    if manifest["target"] != target:
        raise Refused(f"the image was built for {manifest['target']}, but the device is {target}")
    if target in ESP_TARGETS:
        irreversible = manifest["configuration"].get("irreversible")
        if irreversible is None:
            raise Refused("the manifest does not tell whether the image changes eFuses; build it again")
        if irreversible:
            raise Refused(f"the image would change eFuses at its first start: {', '.join(irreversible)}")
    artifacts = []
    for item in manifest["artifacts"]:
        if item["role"] not in ("flash", "softdevice"):
            continue
        if target in ESP_TARGETS and not re.fullmatch(r"0x[0-9a-fA-F]+", item.get("offset", "")):
            raise Refused("the manifest has no flash offsets")
        source = manifest_path.parent / item["path"]
        copy = folder / f"{len(artifacts)}-{source.name}"
        try:
            shutil.copyfile(source, copy)
        except OSError as error:
            raise Refused(f"{source} cannot be read: {error}") from error
        if sha256(copy) != item["sha256"]:
            raise Refused(f"{source} is not the file described by the manifest")
        if target not in ESP_TARGETS and any(area.start < APPROTECT.stop and APPROTECT.start < area.stop for area in hex_ranges(copy)):
            raise Refused(f"{source.name} would change the readback protection")
        artifacts.append({**item, "path": copy.name})
    if not any(item["role"] == "flash" for item in artifacts):
        raise Refused("the manifest has no image to write")
    if target not in ESP_TARGETS and len(artifacts) > MAX_NRF_IMAGES:
        raise Refused(f"the manifest has more than {MAX_NRF_IMAGES} images to write")
    manifest["artifacts"] = artifacts
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def save_known_good(device_id: str, folder: Path) -> None:
    final = known_good_manifest(device_id).parent
    new, old = final.with_name(f"{device_id}.new"), final.with_name(f"{device_id}.old")
    for leftover in (new, old):
        shutil.rmtree(leftover, ignore_errors=True)
    shutil.copytree(folder, new)
    if final.exists():
        final.rename(old)
    new.rename(final)
    shutil.rmtree(old, ignore_errors=True)


def chip_target(output: str) -> str:
    """Return the target that matches the chip named by esptool 4 or 5, or the chip name itself."""
    names = re.findall(r"(?:Chip is|Chip type:|Detecting chip type\.\.\.)\s+(ESP[\w-]+)", output)
    name = names[-1].upper() if names else ""
    if name.startswith(("ESP8266", "ESP8285")):
        return "esp8266"
    if name.startswith("ESP32-S3"):
        return "esp32s3"
    return "esp32" if re.fullmatch(r"ESP32(-(D|U|S0|PICO).*)?", name) else name


class EspProgrammer:
    def __init__(self, command: list[str], target: str, port: str, baud: int, execute: Execute) -> None:
        self.command = [*command, "--port", port, "--baud", str(baud), "--before", "default_reset", "--after", "hard_reset"]
        self.target = target
        self.execute = execute

    def identify(self) -> str:
        """Check the chip type and return the chip's own address. This resets the board."""
        output = self.execute("identify", [*self.command, "chip_id"], IDENTIFY_SECONDS)
        if (found := chip_target(output)) != self.target:
            raise Refused(f"the connected chip is {found or 'unknown'}, but the device is {self.target}")
        address = re.search(r"^MAC:\s*([0-9a-f:]{17,})", output, re.IGNORECASE | re.MULTILINE)
        if not address:
            raise Failed("the chip did not report its MAC address")
        return f"mac-{address.group(1).lower()}"

    def reset(self) -> None:
        """identify() already ended with a reset."""

    def erase(self) -> None:
        self.execute("erase", [*self.command, "--chip", self.target, "erase_flash"], ERASE_SECONDS)

    def write(self, folder: Path, manifest: dict[str, Any]) -> None:
        settings = [
            value
            for name, setting in sorted(manifest["configuration"]["flash_settings"].items())
            if name in ("flash_mode", "flash_freq", "flash_size")
            for value in (f"--{name}", setting)
        ]
        files = [value for item in manifest["artifacts"] for value in (item["offset"], str(folder / item["path"]))]
        # esptool compares the written flash with the files, and refuses chips with active security features.
        self.execute("write", [*self.command, "--chip", self.target, "write_flash", *settings, *files], WRITE_SECONDS)


class NrfProgrammer:
    def __init__(self, command: list[str], port: str, execute: Execute) -> None:
        self.command = command
        self.port = port
        self.execute = execute

    def identify(self) -> str:
        """Find the J-Link behind the serial port of the device, and return the number of the chip connected to it."""
        rows = [line.split() for line in self.execute("list programmers", [*self.command, "--com"], IDENTIFY_SECONDS).splitlines()]
        serials = {
            row[0]
            for row in rows
            if len(row) >= 2 and row[0].isdigit() and lab.port_matches_path({"port": row[1]}, self.port)
        }
        if len(serials) != 1:
            raise Refused(f"port {self.port} does not belong to exactly one J-Link")
        serial = serials.pop()
        self.command = [*self.command, "-f", "nrf52", "--snr", serial]
        output = self.execute("identify", [*self.command, "--deviceversion"], IDENTIFY_SECONDS)
        if not re.search(r"\bNRF52832", output, re.IGNORECASE):
            raise Refused(f"the connected chip is not an nRF52832: {output.strip()[:80]}")
        # The J-Link can be moved to another board, so its own serial number does not identify the target.
        read = [*self.command, "--memrd", f"0x{NRF_DEVICE_ID:08X}", "--n", "8"]
        output = self.execute("read the chip number", read, IDENTIFY_SECONDS)
        words = re.search(rf"^0x{NRF_DEVICE_ID:08X}:\s*([0-9A-F]{{8}})\s+([0-9A-F]{{8}})\b", output, re.IGNORECASE | re.MULTILINE)
        if not words:
            raise Failed("the chip did not report its number")
        return f"nrf-{words.group(2)}{words.group(1)}".lower()

    def reset(self) -> None:
        self.execute("reset", [*self.command, "--reset"], IDENTIFY_SECONDS)

    def erase(self) -> None:
        # Not --recover: it also removes readback protection.
        self.execute("erase", [*self.command, "--eraseall"], ERASE_SECONDS)

    def write(self, folder: Path, manifest: dict[str, Any]) -> None:
        for item in manifest["artifacts"]:
            command = [*self.command, "--program", str(folder / item["path"]), "--sectorerase", "--verify"]
            self.execute(f"write {item['role']}", command, WRITE_SECONDS)
        self.reset()


def run_tool(command: list[str], timeout: float) -> tuple[int, str]:
    environment = {**os.environ, "PYTHONUTF8": "1"}
    result = subprocess.run(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment,
        text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout,
    )
    return result.returncode, result.stdout


def recorded(run: Run) -> Execute:
    """Return a runner that keeps the tool output in the evidence bundle."""

    def execute(step: str, command: list[str], timeout: float) -> str:
        run.recorder.feed(f"$ {subprocess.list2cmdline(command)}\n".encode())
        try:
            code, output = run_tool(command, timeout)
        except subprocess.TimeoutExpired:
            raise Failed(f"{step} did not finish within {timeout} s") from None
        except OSError as error:
            raise Refused(f"{step} could not start: {error}") from error
        run.recorder.feed(output.encode() + b"\n")
        if code:
            lines = [line.strip() for line in output.splitlines() if line.strip()] or ["no output"]
            cause = next((line for line in lines if "error" in line.lower()), lines[-1])
            raise Failed(f"{step} failed with exit code {code}: {cause}")
        return output

    return execute


def http_transport(device_id: str, device: dict[str, Any], profile: str | None) -> HttpTransport:
    """Return the transport to the only HTTP endpoint of the device, or to the one with this name."""
    found = [
        item
        for name, item in device.get("endpoints", {}).items()
        if item["protocol"] == "http" and profile in (None, name)
    ]
    if len(found) != 1:
        raise Refused(f"device {device_id} has {len(found)} matching http endpoints; save one, or select it with --profile")
    route = found[0].get("path", "")
    return HttpTransport(f"http://{found[0]['host']}:{found[0].get('port') or 80}/{route.lstrip('/')}")


def check_address(client: CiotClient, core: Any, hardware_id: str) -> None:
    """Require the board that was written: a network address can move to another one."""
    types, data = client.protocol.IfaceType, client.protocol.DataType
    position = list(core.data.ciot.info.ifaces).index(types.IFACE_TYPE_SYS)
    number = client.get_data(position, types.IFACE_TYPE_SYS, data.DATA_TYPE_INFO).message.data.sys.info.device_id
    if f"mac-{number.hex(':')}" != hardware_id:
        raise Failed("another board answers at the saved address")


def wait_for_core(transport: Transport, protocol: Any, run: Run, hardware_id: str = "") -> None:
    """Require two Core info answers some seconds apart, without a crash in between."""
    client = CiotClient(transport, protocol, 2.0)
    client.redactor = run.redactor
    seconds = NETWORK_HEALTH_SECONDS if transport.kind == "http" else HEALTH_SECONDS
    deadline = time.monotonic() + seconds
    first: float | None = None
    problem = ""

    def collect(logs: str) -> None:
        nonlocal first
        boots = run.recorder.boots
        run.recorder.feed(logs.encode())
        if run.recorder.faults or run.recorder.boots >= BOOT_LOOP:
            raise Failed("the firmware crashed or restarted repeatedly")
        if run.recorder.boots != boots:
            first = None

    while time.monotonic() < deadline:
        try:
            with client:
                while time.monotonic() < deadline:
                    try:
                        response = client.get_data(
                            0, protocol.IfaceType.IFACE_TYPE_CIOT, protocol.DataType.DATA_TYPE_INFO
                        )
                    except TransportError:
                        raise
                    except ClientError as error:
                        collect(error.logs)
                        first, problem = None, str(error)
                        continue
                    collect(response.logs)
                    if not response.ok:
                        first, problem = None, response.error_name
                    elif first is None:
                        first = time.monotonic()
                        run.add_message(response.message)
                    elif time.monotonic() - first >= STABLE_SECONDS:
                        if transport.kind == "http":
                            check_address(client, response.message, hardware_id)
                        return
                    time.sleep(0.5)
        except TransportError as error:
            # A board with native USB is absent for a moment after the reset.
            collect(error.logs)
            first, problem = None, str(error)
            time.sleep(0.5)
    raise Failed(f"the firmware did not answer Core info requests within {seconds} s: {problem or 'no second answer'}")


def operate(
    operation: str,
    device_id: str,
    owner: str,
    profile: str,
    tools: dict[str, list[str] | None],
    known: Iterable[str],
    protocol: Any = None,
    manifest_path: Path | None = None,
    keep: bool = False,
    baud: int = FLASH_BAUD,
    kind: str = "uart",
) -> dict[str, Any]:
    """Run flash, reset, erase, or recover on one board and return the evidence summary."""
    lab.validate_name(device_id, "device id")
    base = lab.state_path().parent
    known = list(known)
    # The checks come after the lock: an operation that ran meanwhile can have changed what is allowed.
    with lab.state_lock(base / "locks" / device_id), tempfile.TemporaryDirectory(prefix="image-", dir=base) as temporary:
        folder = Path(temporary)
        manifest = None
        try:
            device, serial = authorize(operation, device_id, owner, profile)
            esp = device["target"] in ESP_TARGETS
            command = tools["esptool" if esp else "nrfjprog"]
            if not command:
                raise Refused(f"{'esptool' if esp else 'nrfjprog'} was not found")
            if (keep or operation == "recover") and not importlib.util.find_spec("serial"):
                raise Refused("Python package pyserial is not installed, so the firmware could not be checked")
            if operation == "recover":
                if device["target"] not in RECOVERY.get(device.get("recovery", ""), ()):
                    raise Refused(f"no automatic recovery method is recorded for device {device_id}")
                manifest_path = known_good_manifest(device_id)
            health: Transport = UartTransport(serial["port"], serial["baud"])
            if kind == "http" and (keep or operation == "recover"):
                health = http_transport(device_id, device, None)
            if operation in ("flash", "recover"):
                assert manifest_path is not None
                manifest = stage_image(manifest_path, device["target"], folder)
        except Refused as error:
            return refused(operation, device_id, str(error), known)
        return perform(operation, device_id, device, serial, command, known, protocol, folder, manifest, keep, baud, health)


def perform(
    operation: str,
    device_id: str,
    device: dict[str, Any],
    serial: dict[str, Any],
    command: list[str],
    known: Iterable[str],
    protocol: Any,
    folder: Path,
    manifest: dict[str, Any] | None,
    keep: bool,
    baud: int,
    health: Transport,
) -> dict[str, Any]:
    redactor = Redactor()
    for value in known:
        redactor.learn_value(value)
    details: dict[str, Any] = {
        "device": {"id": device_id, "target": device["target"], "board": device["board"]},
        "port": serial["port"],
        "needs_human": False,
    }
    if manifest:
        details["source"] = manifest["source"]
        details["known_good_saved"] = False
    run = Run(operation, device_id, redactor, [], details)
    if manifest:
        shutil.copyfile(folder / "manifest.json", run.path / "build.json")
    execute = recorded(run)
    if device["target"] in ESP_TARGETS:
        programmer: EspProgrammer | NrfProgrammer = EspProgrammer(command, device["target"], serial["port"], baud, execute)
    else:
        programmer = NrfProgrammer(command, serial["port"], execute)
    failed: list[str] = []
    blocked: list[str] = []
    try:
        details["device"]["hardware_id"] = programmer.identify()
        check_hardware(device_id, details["device"]["hardware_id"])
        if operation == "recover":
            # Set before the first change, so that it also stays when this process is killed.
            set_needs_human(device_id, "a recovery was started and did not finish")
            details["needs_human"] = True
        if operation == "reset":
            programmer.reset()
        if operation in ("erase", "recover"):
            programmer.erase()
        if manifest:
            programmer.write(folder, manifest)
        if operation == "recover" or keep:
            wait_for_core(health, protocol, run, details["device"]["hardware_id"])
        if operation == "recover":
            set_needs_human(device_id, "")
            details["needs_human"] = False
        if keep:
            save_known_good(device_id, folder)
            details["known_good_saved"] = True
    except Refused as error:
        # After the first change of a recovery, a tool that does not start leaves the board without firmware.
        (failed if details["needs_human"] else blocked).append(str(error))
    except KeyboardInterrupt:
        blocked.append("the operation was interrupted, so the content of the flash is unknown")
    except Failed as error:
        failed.append(str(error))
        if operation == "recover":
            set_needs_human(device_id, f"recovery failed: {redactor.text(str(error))}")
            details["needs_human"] = True
    return run.finish(failed, blocked)
