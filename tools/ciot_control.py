"""Control GPIO and restart boards through the CIOT API, and tell how strong the evidence is."""
from __future__ import annotations

import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_state as lab  # noqa: E402
from ciot_client import (  # noqa: E402
    CiotClient,
    ClientError,
    DeviceBusy,
    HttpTransport,
    Response,
    Transport,
    TransportError,
    UartTransport,
)
from ciot_flash import ESP_TARGETS, Failed, Refused  # noqa: E402
from ciot_run import Run, refused  # noqa: E402

HOST_URL = "http://127.0.0.1:5050/v1/device"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# Host firmware keeps the GPIO states in a 64-bit mask.
HOST_PINS = range(64)
MAX_PINS = 16
REQUEST_SECONDS, CONNECT_SECONDS, RESTART_SECONDS = 2.0, 10, 30
# The lease must not end during an action: the longest ones are a restart, and setting all pins one by one.
ACTION_SECONDS = 120
BLINK_MS = 500
# Reset reason after a restart by software: esp_reset_reason() on ESP chips, RESETREAS on nRF52.
ESP_SOFTWARE_RESET, NRF_SOFTWARE_RESET = 3, 4
OPERATIONS = {"configure": "gpio", "set": "gpio", "read": "read", "restart": "reset"}
HOST_RESTART = "host programs do not come back after a SYS restart; run them again instead"


def board_transport(
    operation: str, device_id: str, owner: str | None, kind: str, profile: str | None, pins: list[int]
) -> tuple[dict[str, Any], Transport]:
    """Return the device and an unopened transport, only if this session may run the operation.

    The lease is extended over an operation that changes something.
    """
    path = lab.state_path()
    with lab.state_lock(path):
        state = lab.load_state(path)
        device = state["devices"].get(device_id, {})
        serial = device.get("profiles", {}).get(profile or "runtime", {}).get("serial", {}) if kind == "uart" else {}
        if refusal := lab.device_refusal(state, device_id, operation, owner, serial.get("port"), pins):
            raise Refused(refusal[1])
        if operation == "reset" and device["target"] in lab.HOST_TARGETS:
            raise Refused(HOST_RESTART)
        if operation not in lab.READ_OPERATIONS:
            lease = lab.active_lease(state, device_id)
            if not lease or lease["owner"] != owner:
                raise Refused(f"device {device_id} is not leased by this session; run acquire-lease first")
            lease["expires_at"] = max(lease["expires_at"], int(time.time()) + ACTION_SECONDS)
            lab.save_state(path, state)
    if kind == "uart":
        if not serial.get("port"):
            raise Refused(f"device {device_id} has no saved serial profile {profile or 'runtime'}")
        return device, UartTransport(serial["port"], serial["baud"])
    found = [
        item
        for name, item in device.get("endpoints", {}).items()
        if item["protocol"] == "http" and profile in (None, name)
    ]
    if len(found) != 1:
        raise Refused(f"device {device_id} has {len(found)} matching http endpoints; save one, or select it with --profile")
    route = found[0].get("path", "")
    return device, HttpTransport(f"http://{found[0]['host']}:{found[0].get('port') or 80}/{route.lstrip('/')}")


class Session:
    """One connection to one device whose identity was checked."""

    def __init__(self, client: CiotClient, run: Run, device: dict[str, Any] | None) -> None:
        self.client = client
        self.run = run
        self.device = device
        self.types = client.protocol.IfaceType
        self.data = client.protocol.DataType
        self.ids: dict[int, int] = {}
        self.opened = False
        take_log = client.transport.take_log

        def record() -> bytes:
            # The recorder needs the text before redaction to find faults and boot messages.
            # Without a log, it may be in use by the thread that reads a host program.
            if data := take_log():
                run.recorder.feed(data)
            return b""

        client.transport.take_log = record  # type: ignore[method-assign]

    def exchange(
        self, iface: int, request: Any, timeout: float | None = None, client: CiotClient | None = None
    ) -> Response:
        """Send a request, or read data when `request` is a data type. The answer can be an error."""
        if iface not in self.ids:
            raise Refused(f"the firmware has no {self.types.Name(iface)} interface")
        client = client or self.client
        if isinstance(request, int):
            response = client.get_data(self.ids[iface], iface, request, timeout)
        else:
            response = client.request(self.ids[iface], iface, request, timeout)
        self.run.add_message(response.message)
        return response

    def ask(self, iface: int, request: Any, timeout: float | None = None) -> Response:
        if isinstance(request, dict):
            request = self.client.protocol.MsgData(**request)
        response = self.exchange(iface, request, timeout)
        if not response.ok:
            raise Failed(f"{self.types.Name(iface)} answered {response.error_name}")
        return response

    def connect(self) -> None:
        if not self.opened:
            self.client.transport.open(self.client.timeout)
            self.opened = True
        self.ids = {self.types.IFACE_TYPE_CIOT: 0}
        core = self.ask(self.types.IFACE_TYPE_CIOT, self.data.DATA_TYPE_INFO).message.data.ciot.info
        for position, iface in enumerate(core.ifaces):
            self.ids.setdefault(iface, position)
        self.check_identity(self.ask(self.types.IFACE_TYPE_SYS, self.data.DATA_TYPE_INFO).message.data.sys.info)

    def close(self) -> None:
        self.client.take_logs()
        self.client.transport.close()
        self.opened = False

    def wait(self, seconds: float) -> None:
        """Connect as soon as the device answers. An open port stays open: opening it can reset a board."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                return self.connect()
            except ClientError as error:
                if isinstance(error, TransportError):
                    self.close()
                if time.monotonic() >= deadline:
                    raise
            time.sleep(0.5)

    def check_identity(self, info: Any) -> None:
        # Older firmware and older protobufs have neither field.
        number = getattr(info, "device_id", b"")
        self.run.details["firmware"] = {
            "hw_name": info.hw_name,
            "build_id": getattr(info, "build_id", ""),
            "device_id": number.hex(":"),
        }
        hardware = enum_name(self.client.protocol, "SysHw", info.hw_type, "SYS_HW_")
        if self.device is None or self.device["target"] in lab.HOST_TARGETS:
            if hardware not in ("win32", "linux"):
                raise Refused(f"the program at this address reports the hardware {hardware}, not a host")
            return
        # The nRF52 firmware sends its two number words with the lowest byte first.
        reported = f"mac-{number.hex(':')}" if self.device["target"] in ESP_TARGETS else f"nrf-{number[::-1].hex()}"
        known = self.device.get("hardware_id", "")
        if number and known and reported != known:
            raise Refused("the board that answers is not the registered one")
        # The USB identity was checked for a serial port, but a network address can move to another board.
        if self.client.transport.kind != "uart" and not (number and known):
            raise Refused(
                "the board at this address cannot be identified: it needs firmware that reports device_id, "
                "and a hardware_id recorded by flash or reset"
            )

    def pins(self) -> list[dict[str, Any]]:
        gpio = self.types.IFACE_TYPE_GPIO
        config = self.ask(gpio, self.data.DATA_TYPE_CONFIG).message.data.gpio.config
        states = self.ask(gpio, self.data.DATA_TYPE_STATUS).message.data.gpio.status.states
        protocol = self.client.protocol
        return [
            {
                "pin": pin.num,
                "mode": enum_name(protocol, "GpioMode", pin.mode, "GPIO_MODE_"),
                "pull": enum_name(protocol, "GpioPull", pin.pull, "GPIO_PULL_"),
                "state": enum_name(protocol, "GpioState", states[index], "GPIO_STATE_") if index < len(states) else None,
            }
            for index, pin in enumerate(config.pins)
        ]


def enum_name(protocol: Any, enum: str, number: int, prefix: str) -> str:
    value = protocol.MsgData.DESCRIPTOR.file.pool.FindEnumTypeByName(f"Ciot.{enum}").values_by_number.get(number)
    return value.name.removeprefix(prefix).lower() if value else str(number)


def configure(session: Session, pins: dict[int, tuple[str, str]], blink_ms: int) -> None:
    before = session.pins()
    if session.device is not None:
        safe = session.device.get("safe_gpio_pins", [])
        # The new configuration replaces the whole list, so the firmware would lose control of these.
        if used := [str(item["pin"]) for item in before if item["mode"] != "disabled" and item["pin"] not in safe]:
            raise Refused(f"the firmware uses pins that are not declared safe: {', '.join(used)}")
    entries = [
        {"num": pin, "mode": f"GPIO_MODE_{mode.upper()}", "pull": f"GPIO_PULL_{pull.upper()}"}
        for pin, (mode, pull) in pins.items()
    ]
    session.ask(session.types.IFACE_TYPE_GPIO, {"gpio": {"config": {"pins": entries, "blink_interval": blink_ms}}})
    after = session.run.details["pins"] = session.pins()
    if {item["pin"]: (item["mode"], item["pull"]) for item in after} != pins:
        raise Failed("the configuration read back is not the one that was sent")
    if broken := [str(item["pin"]) for item in after if item["state"] == "error"]:
        raise Failed(f"the device reports the error state for pins {', '.join(broken)}")


def set_states(session: Session, pins: dict[int, str]) -> None:
    configured = session.pins()
    # The request selects a pin by its position in the configuration, and the firmware does not check the position.
    positions = {item["pin"]: index for index, item in enumerate(configured) if item["mode"] == "output"}
    if absent := [str(pin) for pin in pins if pin not in positions]:
        raise Refused(f"pins not configured as output: {', '.join(absent)}; run gpio configure first")
    for pin, state in pins.items():
        change = {"num": positions[pin], "state": f"GPIO_STATE_{state.upper()}"}
        session.ask(session.types.IFACE_TYPE_GPIO, {"gpio": {"request": {"set_state": change}}})
    after = session.run.details["pins"] = session.pins()
    found = {item["pin"]: item["state"] for item in after}
    if wrong := [f"{pin} is {found.get(pin)}, not {state}" for pin, state in pins.items() if found.get(pin) != state]:
        raise Failed(f"unexpected state after the request: {'; '.join(wrong)}")


def restart(session: Session) -> None:
    """Restart the board and require proof: an answer alone can come from firmware that never restarted."""
    assert session.device is not None
    sys_iface, status_type = session.types.IFACE_TYPE_SYS, session.data.DATA_TYPE_STATUS

    def status() -> dict[str, int]:
        value = session.ask(sys_iface, status_type).message.data.sys.status
        return {"reset_reason": value.reset_reason, "reset_count": value.reset_count}

    before = session.run.details["before"] = status()
    session.client.take_logs()
    boundary = session.run.recorder.boundary()
    try:
        session.ask(sys_iface, {"sys": {"request": {"cmd": "SYS_REQ_CMD_RESTART"}}})
    except DeviceBusy:
        raise
    except ClientError as error:
        # Expected: the board restarts instead of answering.
        if isinstance(error, TransportError):
            session.close()
    expected = ESP_SOFTWARE_RESET if session.device["target"] in ESP_TARGETS else NRF_SOFTWARE_RESET
    deadline = time.monotonic() + RESTART_SECONDS
    while True:
        try:
            session.wait(max(0.0, deadline - time.monotonic()))
            after = session.run.details["after"] = status()
        except ClientError as error:
            if time.monotonic() >= deadline:
                raise Failed(f"the board did not answer within {RESTART_SECONDS} s after the restart request: {error}") from error
            continue
        if after != before or session.run.recorder.booted_after(boundary):
            if after["reset_reason"] != expected:
                raise Failed(f"the board restarted with reset reason {after['reset_reason']}, not by software")
            return
        if time.monotonic() >= deadline:
            raise Refused("the board answers, but its status and log do not prove that it restarted")
        time.sleep(0.5)


def control(
    action: str,
    device_id: str | None,
    owner: str | None,
    protocol: Any,
    known: Iterable[str],
    pins: dict[int, Any] | None = None,
    kind: str = "uart",
    profile: str | None = None,
    url: str = HOST_URL,
    blink_ms: int = BLINK_MS,
) -> dict[str, Any]:
    """Run one action on a registered board, or on a host program when there is no device ID."""
    pins = pins or {}
    known = list(known)
    name = lab.validate_name(device_id, "device id") if device_id is not None else "host"
    # The checks come after the lock: an operation that ran meanwhile can have changed what is allowed.
    with lab.state_lock(lab.state_path().parent / "locks" / name):
        return locked_control(action, device_id, owner, protocol, known, pins, kind, profile, url, blink_ms)


def locked_control(
    action: str,
    device_id: str | None,
    owner: str | None,
    protocol: Any,
    known: list[str],
    pins: dict[int, Any],
    kind: str,
    profile: str | None,
    url: str,
    blink_ms: int,
) -> dict[str, Any]:
    name = device_id or "host"
    bundle = action if action == "restart" else f"gpio-{action}"
    device = None
    try:
        if len(pins) > MAX_PINS:
            raise Refused(f"at most {MAX_PINS} pins can be used")
        if device_id is not None:
            device, transport = board_transport(OPERATIONS[action], device_id, owner, kind, profile, sorted(pins))
        elif action == "restart":
            raise Refused(HOST_RESTART)
        elif urllib.parse.urlsplit(url).hostname not in LOOPBACK:
            raise Refused("a host program must be on this computer; register a board to use it")
        elif outside := [str(pin) for pin in sorted(pins) if pin not in HOST_PINS]:
            raise Refused(f"pins not available on a host: {', '.join(outside)}")
        else:
            transport = HttpTransport(url)
    except Refused as error:
        return refused(bundle, name, str(error), known)
    # The nRF52 driver of ciot_c also keeps the states in memory and does not drive the pins.
    simulated = action != "restart" and (device is None or device["target"] not in ESP_TARGETS)
    details: dict[str, Any] = {
        "action": action,
        "evidence": "simulated" if simulated else "api_reported",
        "transport": transport.kind,
        "device": {"id": device_id, "target": device["target"], "board": device["board"]} if device else None,
    }
    client = CiotClient(transport, protocol, REQUEST_SECONDS)
    for value in known:
        client.redactor.learn_value(value)
    run = Run(bundle, name, client.redactor, [], details)
    session = Session(client, run, device)
    failed: list[str] = []
    blocked: list[str] = []
    connected = False
    try:
        session.wait(CONNECT_SECONDS)
        connected = True
        if action == "configure":
            configure(session, pins, blink_ms)
        elif action == "set":
            set_states(session, pins)
        elif action == "read":
            details["pins"] = session.pins()
        else:
            restart(session)
    except Refused as error:
        blocked.append(str(error))
    except Failed as error:
        failed.append(str(error))
    except ClientError as error:
        # Before the first answer, nothing is known about the firmware.
        (failed if connected else blocked).append(f"the device did not complete the request: {error}")
    except KeyboardInterrupt:
        blocked.append("the action was interrupted")
    finally:
        session.close()
    return run.finish(failed, blocked)
