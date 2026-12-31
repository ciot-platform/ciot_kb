"""Check and run scenarios: reviewed JSON files that describe one validation from build to cleanup."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import secrets
import signal
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import ciot_control
import ciot_fixtures as fixtures
import local_state as lab
from ciot_build import output_name
from ciot_client import CiotClient, ClientError, DeviceBusy, HttpTransport, MqttTransport, Redactor
from ciot_control import HOST_PINS, HOST_URL, MAX_PINS, Session, board_transport
from ciot_flash import ESP_TARGETS, Failed, Refused
from ciot_run import HostProgram, Run, find_program, refused

SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
SCHEMA = 1
TARGETS = ("windows", "linux", "wsl", "esp32", "esp32s3", "esp8266", "nrf52-pca10040", "nrf52840-pca10059")
# Joins the Wi-Fi network by itself, so the board can be reached over HTTP.
NETWORK_CONFIG = "examples/testbench/esp32/sdkconfig.network"
NETWORK_TARGETS = ("esp32", "esp32s3")
# The testbench is the only firmware that every scenario can rely on.
TESTBENCH = {
    "windows": "examples/testbench/host",
    "linux": "examples/testbench/host",
    "wsl": "examples/testbench/host",
    "esp32": "examples/testbench/esp32",
    "esp32s3": "examples/testbench/esp32",
    "esp8266": "examples/testbench/esp8266",
    "nrf52-pca10040": "examples/testbench/nrf",
    "nrf52840-pca10059": "examples/testbench/nrf",
}
MAX_SECONDS, CLEANUP_SECONDS, REQUEST_SECONDS = 3600, 60, 5.0
MAX_STEPS, MAX_BURST, MAX_FLOOD = 100, 32, 1000
# Between the requests of a flood, so that the device can take each one.
FLOOD_PAUSE = 0.02
# Longer than the bounded operations that can still be running when the time of the scenario ends.
LEASE_MARGIN = 1800
DATA_TYPES = {"config": 2, "status": 3, "info": 5}
# Interfaces that have their own steps, with checks that a plain message would go around.
RESERVED = {"SYS": "restart", "GPIO": "gpio_configure or gpio_set"}
SEND_OPERATIONS = {"OTA": "ota", "DFU": "dfu", "STORAGE": "erase"}
PLACEHOLDER = re.compile(r"\$\{([a-z0-9_.-]+)\}")
MATCHERS = {"min", "max", "not", "match", "hex", "ip", "size"}


@dataclass(frozen=True)
class Kind:
    required: frozenset[str]
    optional: frozenset[str] = frozenset()
    operation: str = ""
    # Whether the step proves something about the firmware, and who noticed the effect.
    evidence: str = ""


def kind(required: str = "", optional: str = "", operation: str = "", evidence: str = "") -> Kind:
    return Kind(frozenset(required.split()), frozenset(optional.split()), operation, evidence)


STEPS = {
    "build": kind(optional="fresh"),
    "deploy": kind(operation="flash"),
    "check_build": kind(optional="within", operation="read", evidence="api_reported"),
    "read": kind("iface data", "expect expect_error within via", "read", "api_reported"),
    "send": kind("iface data", "expect expect_error seconds via", "configure", "api_reported"),
    "flood": kind("iface data count via", "", "read"),
    "burst": kind("iface data count", "min_ok min_busy over port", "read", "api_reported"),
    "expect_log": kind("pattern", "within", "read", "api_reported"),
    "gpio_configure": kind("pins", "blink_ms", "gpio", "api_reported"),
    "gpio_set": kind("pins", "", "gpio", "api_reported"),
    "restart": kind(operation="reset", evidence="api_reported"),
    "reset": kind(operation="reset"),
    "fixture_start": kind("id kind", "serve"),
    "fixture_set": kind("id", "faults online"),
    "fixture_events": kind("id event", "where min max within", "", "observed"),
    "wait": kind("seconds"),
}
BOARD_ONLY = {"restart", "reset"}
COMMON = {"do", "on", "note", "transport"}
FIELDS = {"schema", "name", "suite", "covers", "targets", "steps"}
OPTIONAL_FIELDS = {"cleanup", "inputs", "known_issues", "timeout_seconds", "transport"}


class Invalid(ValueError):
    """The scenario file has an error."""


def require(condition: Any, message: str) -> None:
    if not condition:
        raise Invalid(message)


# Values


def resolve(value: Any, lookup: Callable[[str], Any]) -> Any:
    """Replace placeholders. A text that is only a placeholder gets the value with its own type."""
    if isinstance(value, dict):
        return {resolve(key, lookup): resolve(item, lookup) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, lookup) for item in value]
    if not isinstance(value, str):
        return value
    if whole := PLACEHOLDER.fullmatch(value):
        return lookup(whole.group(1))
    return PLACEHOLDER.sub(lambda match: str(lookup(match.group(1))), value)


def placeholders(value: Any) -> set[str]:
    found: set[str] = set()
    resolve(value, lambda name: found.add(name) or name)
    return found


def sample(name: str) -> Any:
    """A value of the right form, to check a scenario before the real one exists."""
    if re.fullmatch(r"pin\d+", name):
        return int(name[3:])
    if name.endswith(".port"):
        return 1
    if name == "host" or name.endswith(".host") or name.startswith("inputs.") and "ip" in name:
        return "192.0.2.1"
    return "x"


def to_bytes(value: Any) -> bytes:
    if isinstance(value, str):
        return value.encode()
    require(isinstance(value, dict) and len(value) == 1, f"bytes need a text, hex, or ip, not {value!r}")
    try:
        if "hex" in value:
            return bytes.fromhex(value["hex"].replace(":", ""))
        if "ip" in value:
            return ipaddress.IPv4Address(value["ip"]).packed
    except (ValueError, AttributeError) as error:
        raise Invalid(f"invalid bytes {value!r}: {error}") from None
    raise Invalid(f"bytes need a text, hex, or ip, not {value!r}")


def fill(message: Any, values: Any) -> Any:
    """Copy plain values into a protobuf message and reject names and types that it does not have."""
    label = message.DESCRIPTOR.name
    require(isinstance(values, dict), f"{label} needs an object")
    for name, value in values.items():
        descriptor = message.DESCRIPTOR.fields_by_name.get(name)
        require(descriptor is not None, f"{label} has no field {name}")
        current = getattr(message, name)
        repeated = hasattr(current, "extend")
        require(not repeated or isinstance(value, list), f"{label}.{name} needs a list")
        if descriptor.message_type is not None:
            for item in value if repeated else [value]:
                part = current.add() if repeated else current
                part.SetInParent()
                fill(part, item)
            continue
        if descriptor.enum_type is not None:
            known = descriptor.enum_type.values_by_name
            require(all(item in known for item in (value if repeated else [value])), f"{label}.{name} has no value {value}")
        try:
            items = [to_bytes(item) if descriptor.type == descriptor.TYPE_BYTES else item for item in (value if repeated else [value])]
            current.extend(items) if repeated else setattr(message, name, items[0])
        except (TypeError, ValueError) as error:
            raise Invalid(f"{label}.{name}: {error}") from None
    return message


def data_field(protocol: Any, iface: str) -> str:
    require(f"IFACE_TYPE_{iface}" in protocol.IfaceType.keys(), f"unknown interface {iface}")
    name = iface.lower()
    require(name in protocol.MsgData.DESCRIPTOR.fields_by_name, f"interface {iface} has no data of its own")
    return name


def check_path(descriptor: Any, path: str) -> str:
    """Return the kind of value at the path: bool, number, text, bytes, list, message, or the name of an enum."""
    current, kind = descriptor, "message"
    for part in path.split("."):
        if part.isdecimal():
            require(kind in ("list", "bytes"), f"{path} has an index on a field that is not a list")
            kind = element if kind == "list" else "number"
            continue
        require(kind == "message" and part in current.fields_by_name, f"unknown field {path}")
        found = current.fields_by_name[part]
        current = found.message_type
        if current is not None:
            element = "message"
        elif found.enum_type is not None:
            element = found.enum_type.full_name
        else:
            element = {found.TYPE_BOOL: "bool", found.TYPE_STRING: "text", found.TYPE_BYTES: "bytes"}.get(found.type, "number")
        # Newer protobuf packages replaced the label.
        repeated = found.is_repeated if hasattr(found, "is_repeated") else found.label == found.LABEL_REPEATED
        kind = "list" if repeated else element
    return kind


def check_expected(expected: Any, kind: str, names: Any = ()) -> None:
    """Reject an expectation that can never be met, or always is. The kind is empty when it is not known."""
    if isinstance(expected, dict):
        require(expected and set(expected) <= MATCHERS, f"unknown matchers in {expected}")
        allowed = {"list": {"size"}, "message": set(), "bool": {"not"}, "number": MATCHERS - {"hex", "ip", "size"}}
        allowed |= {"text": {"not", "match", "size"}, "bytes": MATCHERS - {"min", "max"}, "": MATCHERS}
        require(not (wrong := set(expected) - allowed.get(kind, {"not", "match"})), f"{', '.join(sorted(wrong))} cannot be used here")
        if {"hex", "ip"} & set(expected):
            to_bytes(expected)
        for name in {"min", "max"} & set(expected):
            require(number(expected[name], float("-inf"), float("inf")), f"{name} needs a number")
        require(whole(expected.get("size", 0), 0, 2**31), "size needs a whole number")
        if "match" in expected:
            require(isinstance(expected["match"], str), "match needs a text")
            re.compile(expected["match"])
        if "not" in expected:
            check_expected(expected["not"], kind, names)
        return
    require(kind not in ("list", "message"), "a list needs an index or size, and a message needs one of its fields")
    if kind == "bool":
        require(isinstance(expected, bool), f"expected true or false, not {expected!r}")
    elif kind == "number":
        require(number(expected, float("-inf"), float("inf")), f"expected a number, not {expected!r}")
    elif kind in ("text", "bytes"):
        require(isinstance(expected, str), f"expected a text, not {expected!r}")
    elif kind:
        require(expected in names, f"{kind} has no value {expected}")


def field_value(message: Any, path: str) -> Any:
    """Return the value at the path, or None when the message does not carry that part."""
    current, descriptor = message, None
    for part in path.split("."):
        if part.isdigit():
            if int(part) >= len(current):
                return None
            current = current[int(part)]
            continue
        descriptor = current.DESCRIPTOR.fields_by_name[part]
        if descriptor.message_type is not None and not hasattr(getattr(current, part), "extend") and not current.HasField(part):
            return None
        # A member of a oneof that is not the current one would look like a real zero.
        if descriptor.containing_oneof is not None and not current.HasField(part):
            return None
        current = getattr(current, part)
    if descriptor is not None and descriptor.enum_type is not None and isinstance(current, int):
        value = descriptor.enum_type.values_by_number.get(current)
        return value.name if value else current
    return current


def matches(actual: Any, expected: Any) -> bool:
    if actual is None:
        return False
    if isinstance(actual, bytes) and (isinstance(expected, str) or isinstance(expected, dict) and set(expected) & {"hex", "ip"}):
        return actual == to_bytes(expected)
    if not isinstance(expected, dict):
        return actual == expected
    if set(expected) & {"hex", "ip"} or set(expected) & {"min", "max"} and not number(actual, float("-inf"), float("inf")):
        return False
    if "size" in expected and not hasattr(actual, "__len__"):
        return False
    text = actual.decode("utf-8", errors="replace") if isinstance(actual, bytes) else str(actual)
    return all((
        "min" not in expected or actual >= expected["min"],
        "max" not in expected or actual <= expected["max"],
        "not" not in expected or not matches(actual, expected["not"]),
        "match" not in expected or re.search(expected["match"], text) is not None,
        "size" not in expected or len(actual) == expected["size"],
    ))


def shown(value: Any) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
        return repr(text) if text.isprintable() else value.hex(":")
    return "absent" if value is None else str(value)


# Check of the file


def load(path: Path, protocol: Any) -> dict[str, Any]:
    try:
        content = path.read_bytes()
        scenario = json.loads(content)
        validate(scenario, path.stem, protocol)
    except (OSError, ValueError) as error:
        raise Invalid(f"{path.name}: {error}") from None
    return {**scenario, "sha256": hashlib.sha256(content).hexdigest()}


def validate(scenario: Any, stem: str, protocol: Any) -> None:
    require(isinstance(scenario, dict), "the file must hold an object")
    require(scenario.get("schema") == SCHEMA, f"unsupported schema {scenario.get('schema')}")
    require(not (missing := FIELDS - set(scenario)), f"missing fields: {', '.join(sorted(missing))}")
    require(not (unknown := set(scenario) - FIELDS - OPTIONAL_FIELDS), f"unknown fields: {', '.join(sorted(unknown))}")
    lab.validate_name(str(scenario["name"]), "scenario name")
    lab.validate_name(str(scenario["suite"]), "suite")
    require(scenario["name"] == stem, "the name must be the file name")
    require(isinstance(scenario["covers"], str) and scenario["covers"].strip(), "covers must say what is validated")
    targets = scenario["targets"]
    require(isinstance(targets, list) and targets and set(targets) <= set(TARGETS), f"targets must be some of {', '.join(TARGETS)}")
    require(number(scenario.get("timeout_seconds", 600), 1, MAX_SECONDS), f"timeout_seconds must be from 1 to {MAX_SECONDS}")
    require(scenario.get("transport", "http") in ("uart", "http"), "transport must be uart or http")
    inputs = scenario.get("inputs", {})
    require(isinstance(inputs, dict) and all(isinstance(text, str) and text for text in inputs.values()), "inputs need a description")
    for issue in scenario.get("known_issues", []):
        require(
            isinstance(issue, dict) and set(issue) - {"seen"} == {"issue", "targets", "effect"},
            "known_issues need issue, targets, and effect",
        )
        try:
            re.compile(issue.get("seen", ""))
        except (re.error, TypeError):
            raise Invalid("seen of known_issues is not a regular expression") from None
        require(re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", str(issue["issue"])), f"invalid issue {issue['issue']}")
    steps, cleanup = scenario["steps"], scenario.get("cleanup", [])
    require(isinstance(steps, list) and isinstance(cleanup, list) and steps, "steps and cleanup must be lists")
    require(len(steps) + len(cleanup) <= MAX_STEPS, f"at most {MAX_STEPS} steps are allowed")
    # A step can use only what the steps before it started on the same kind of target.
    started: dict[str, dict[str, str]] = {"host" if target in lab.HOST_TARGETS else "board": {} for target in targets}
    for position, step in enumerate([*steps, *cleanup], 1):
        where = f"step {position}" if position <= len(steps) else f"cleanup step {position - len(steps)}"
        try:
            require(isinstance(step, dict), "a step must be an object")
            places = [place for place in started if step.get("on", place) == place]
            require(places or step.get("on") not in ("board", "host"), "no target runs this step")
            for place in places or list(started):
                check_step(step, started[place], inputs, protocol)
        except (Invalid, re.error) as error:
            raise Invalid(f"{where}: {error}") from None
    for target in targets:
        for transport in [scenario["transport"]] if "transport" in scenario else ["uart", "http"]:
            checks = [step for step in active(steps, target, transport) if STEPS[step["do"]].evidence]
            require(checks, f"no step proves anything on {target} over {transport}")
        if target in lab.HOST_TARGETS:
            require(not (names := {step["do"] for step in active([*steps, *cleanup], target)} & BOARD_ONLY), f"{', '.join(names)} needs a board; add \"on\": \"board\"")


def number(value: Any, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high


def whole(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and number(value, low, high)


def check_step(step: dict[str, Any], started: dict[str, str], inputs: dict[str, str], protocol: Any) -> None:
    require(step.get("do") in STEPS, f"unknown step {step.get('do')}")
    name, spec = step["do"], STEPS[step["do"]]
    given = set(step) - COMMON
    require(not (missing := spec.required - given), f"{name} needs {', '.join(sorted(missing))}")
    require(not (unknown := given - spec.required - spec.optional), f"{name} has no {', '.join(sorted(unknown))}")
    require(step.get("on", "board") in ("board", "host"), "on must be board or host")
    require(step.get("transport", "uart") in ("uart", "http"), "transport must be uart or http")
    for key in ("within", "seconds"):
        require(key not in step or number(step[key], 0.1, 600), f"{key} must be from 0.1 to 600")
    for text in placeholders(step):
        group, _, rest = text.partition(".")
        known = re.fullmatch(r"pin[1-9]\d?", text) or text in ("host", "run", "wifi.ssid", "wifi.password")
        known = known or group == "inputs" and rest in inputs
        known = known or group in started and rest in ("url", "host", "port", "app_url")
        require(known, f"unknown placeholder ${{{text}}}")
    if name in ("read", "send", "flood"):
        check_message(resolve(step, sample), protocol)
        require(name != "flood" or whole(step["count"], 1, MAX_FLOOD), f"count must be a whole number from 1 to {MAX_FLOOD}")
        if via := step.get("via"):
            require(isinstance(via, dict) and set(via) == {"fixture", "pub", "sub"}, "via needs fixture, pub, and sub")
            require(started.get(via["fixture"]) == "mqtt", "via needs an mqtt fixture that was started before")
    elif name == "burst":
        check_message(resolve(step, sample), protocol)
        require(whole(step["count"], 2, MAX_BURST), f"count must be a whole number from 2 to {MAX_BURST}")
        require("min_ok" in step or "min_busy" in step, "burst needs min_ok or min_busy")
        for key in ("min_ok", "min_busy"):
            require(whole(step.get(key, 0), 0, step["count"]), f"{key} must be a whole number up to count")
        require(("over" in step) == ("port" in step), "over and port belong together")
        require(step.get("over", "WIFI") in ("WIFI", "ETH"), "over must be WIFI or ETH")
        require(whole(step.get("port", 80), 1, 65535), "port must be a whole number from 1 to 65535")
    elif name == "expect_log":
        re.compile(step["pattern"])
    elif name.startswith("gpio_"):
        pins = step["pins"]
        require(isinstance(pins, dict) and 0 < len(pins) <= MAX_PINS, f"pins must name 1 to {MAX_PINS} pins")
        # Safe pins differ between boards, so a scenario never names a real one.
        require(all(re.fullmatch(r"\$\{pin[1-9]\d?\}", pin) for pin in pins), "pins must be ${pin1}, ${pin2}, ...")
        allowed = r"(input|output)(:(up|down))?" if name == "gpio_configure" else r"low|high|blinking"
        require(all(re.fullmatch(allowed, str(value)) for value in pins.values()), f"{name} has an invalid pin setting")
        require(whole(step.get("blink_ms", 500), 10, 60000), "blink_ms must be a whole number from 10 to 60000")
    elif name == "fixture_start":
        lab.validate_name(str(step["id"]), "fixture id")
        require(step["id"] not in started, f"fixture {step['id']} was already started")
        require(step["kind"] in fixtures.FAULTS, f"unknown fixture kind {step['kind']}")
        require("serve" not in step or (step["kind"], step["serve"]) == ("http", "app"), "only an http fixture can serve, and only app")
        started[step["id"]] = step["kind"]
    elif name.startswith("fixture_"):
        require(step["id"] in started, f"fixture {step['id']} was not started before")
        faults = step.get("faults", {})
        require(isinstance(faults, dict) and set(faults) <= fixtures.FAULTS[started[step["id"]]], "unknown fault")
        if name == "fixture_set":
            require("faults" in step or "online" in step, "fixture_set needs faults or online")
        else:
            require("min" in step or "max" in step, "fixture_events needs min or max")
            require(all(whole(step.get(key, 0), 0, 2**31) for key in ("min", "max")), "min and max must be whole numbers")
            require(isinstance(step.get("where", {}), dict), "where must be an object")
            for value in resolve(step.get("where", {}), sample).values():
                check_expected(value, "")


def check_message(step: dict[str, Any], protocol: Any) -> None:
    name = data_field(protocol, step["iface"])
    descriptor = protocol.MsgData.DESCRIPTOR.fields_by_name[name].message_type
    if step["do"] == "send":
        require(step["iface"] not in RESERVED, f"use {RESERVED.get(step['iface'])} for {step['iface']}")
        message = fill(protocol.MsgData(), {name: step["data"]})
        if step["iface"] == "UART" and "config" in step["data"]:
            pins = step["data"]["config"].get("gpio", {})
            require(set(pins) == {"rx", "tx", "rts", "cts"}, "a UART configuration must name rx, tx, rts, and cts; -1 means unused")
        require(message.ByteSize() <= 2000, "the message is too large for a CIOT frame")
    else:
        require(step["data"] in DATA_TYPES, f"data must be one of {', '.join(DATA_TYPES)}")
    if "expect_error" in step:
        require("expect" not in step, "expect and expect_error cannot be combined")
        require(step["expect_error"] in protocol.Msg.DESCRIPTOR.fields_by_name["error"].enum_type.values_by_name, "unknown error name")
    expected = step.get("expect", {})
    require(isinstance(expected, dict), "expect must be an object")
    for path, value in expected.items():
        kind = check_path(descriptor, path)
        enum = descriptor.file.pool.FindEnumTypeByName(kind) if "." in kind else None
        try:
            check_expected(value, kind, enum.values_by_name if enum else ())
        except (Invalid, re.error) as error:
            raise Invalid(f"expectation for {path}: {error}") from None


def active(steps: list[dict[str, Any]], target: str, transport: str = "http") -> list[dict[str, Any]]:
    where = "host" if target in lab.HOST_TARGETS else "board"
    transport = "http" if where == "host" else transport
    return [step for step in steps if step.get("on", where) == where and step.get("transport", transport) == transport]


# Run


@dataclass
class Services:
    """What the runner needs from the lab commands.

    `build` takes the target, project, time limit, and ESP configuration, and returns a manifest.
    `operate` programs a board: operation, device, owner, serial profile, and manifest.
    """

    protocol: Any
    known: list[str]
    build: Callable[[str, str, float, str | None], dict[str, Any]]
    build_reasons: Callable[[str], list[str]]
    program_reasons: Callable[[str], list[str]]
    operate: Callable[[str, str, str, str, Path], dict[str, Any]]
    repository: Callable[[], dict[str, Any]]
    wifi: Callable[[], tuple[str, str] | None]


@dataclass
class Options:
    target: str
    device_id: str | None = None
    owner: str = ""
    transport: str = "uart"
    profile: str | None = None
    bind: str = fixtures.LOOPBACK
    inputs: dict[str, str] = field(default_factory=dict)
    reuse_build: bool = False


def configuration(options: Options) -> str | None:
    return NETWORK_CONFIG if options.transport == "http" and options.target in NETWORK_TARGETS else None


def manifest_path(options: Options) -> Path:
    name = output_name(options.target, TESTBENCH[options.target], configuration(options))
    return lab.state_path().parent / "builds" / name / "manifest.json"


@contextmanager
def interruptible() -> Iterator[Callable[[], None]]:
    """Turn every request to stop into KeyboardInterrupt. The yielded call makes the cleanup deaf to them."""
    names = [getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGBREAK") if hasattr(signal, name)]
    if threading.current_thread() is not threading.main_thread():
        yield lambda: None
        return

    def interrupt(*_: Any) -> None:
        raise KeyboardInterrupt

    previous = {name: signal.signal(name, interrupt) for name in names}
    try:
        yield lambda: [signal.signal(name, signal.SIG_IGN) for name in names]  # type: ignore[func-returns-value]
    finally:
        for name, handler in previous.items():
            signal.signal(name, handler)


@contextmanager
def lease(device_id: str | None, owner: str, seconds: float) -> Iterator[None]:
    """Reserve the board, or extend the reservation that the session already has, which then stays."""
    if device_id is None:
        yield
        return
    path = lab.state_path()
    with lab.state_lock(path):
        state = lab.load_state(path)
        if reason := lab.usage_block(device_id, state["devices"][device_id]):
            raise Refused(reason)
        current = lab.active_lease(state, device_id)
        if current and current["owner"] != owner:
            raise Refused(lab.lease_conflict(device_id, current))
        now = int(time.time())
        expires = now + int(seconds) + LEASE_MARGIN
        if current:
            current["expires_at"] = max(current["expires_at"], expires)
        else:
            state["leases"][device_id] = {"owner": owner, "acquired_at": now, "expires_at": expires}
        lab.save_state(path, state)
    try:
        yield
    finally:
        if not current:
            with lab.state_lock(path):
                state = lab.load_state(path)
                if state["leases"].get(device_id, {}).get("owner") == owner:
                    del state["leases"][device_id]
                    lab.save_state(path, state)


class Runner:
    def __init__(self, scenario: dict[str, Any], options: Options, services: Services) -> None:
        self.scenario = scenario
        self.options = options
        self.services = services
        self.protocol = services.protocol
        self.host = options.target in lab.HOST_TARGETS
        self.steps = active(scenario["steps"], options.target, options.transport)
        self.cleanup_steps = active(scenario.get("cleanup", []), options.target, options.transport)
        self.values: dict[str, Any] = {"host": options.bind, "run": secrets.token_hex(4)}
        self.values.update({f"inputs.{name}": value for name, value in options.inputs.items()})
        self.device: dict[str, Any] | None = None
        self.session: Session | None = None
        self.program: HostProgram | None = None
        self.fixtures: dict[str, dict[str, Any]] = {}
        self.manifest: dict[str, Any] | None = None
        self.touched = False
        self.deadline = 0.0
        self.log_start = 0
        self.results: list[dict[str, Any]] = []

    # Before anything is touched

    def preflight(self) -> list[str]:
        """Return every reason that keeps the scenario from running here."""
        options, steps = self.options, [*self.steps, *self.cleanup_steps]
        names = {step["do"] for step in steps}
        used = placeholders(steps)
        reasons = []
        if options.target not in TESTBENCH:
            reasons.append(f"there is no testbench firmware for {options.target}")
        elif "build" in names:
            reasons += self.services.build_reasons(options.target)
        safe = list(HOST_PINS)[1:]
        if not self.host:
            state = lab.load_state(lab.state_path())
            self.device = state["devices"].get(options.device_id)
            if self.device is None:
                return [f"unknown device {options.device_id}"]
            safe = self.device.get("safe_gpio_pins", [])
            if "fixture_start" in names and ipaddress.IPv4Address(options.bind).is_loopback:
                reasons.append("a board cannot reach fixtures on the loopback address; use --bind")
        pins = sorted({int(name[3:]) for name in used if re.fullmatch(r"pin\d+", name)})
        if pins and pins[-1] > len(safe):
            reasons.append(f"the scenario needs {pins[-1]} safe GPIO pins, and {len(safe)} are declared")
        self.values.update({f"pin{index}": pin for index, pin in enumerate(safe, 1)})
        if wanted := scenario_transport(self.scenario, self.host, options):
            reasons.append(wanted)
        if absent := [name for name in self.scenario.get("inputs", {}) if f"inputs.{name}" in used and name not in options.inputs]:
            reasons += [f"input {name} is missing: {self.scenario['inputs'][name]}" for name in absent]
        if {"wifi.ssid", "wifi.password"} & used or configuration(options):
            network = self.services.wifi()
            if network is None:
                reasons.append("no test Wi-Fi network is saved in ciot_c")
            else:
                self.values["wifi.ssid"], self.values["wifi.password"] = network
        for step in steps:
            if step["do"] in ("read", "send", "flood", "burst"):
                try:
                    check_message(resolve(step, lambda name: self.values.get(name, sample(name))), self.protocol)
                except Invalid as error:
                    reasons.append(f"the given values do not fit: {error}")
        if self.device is not None and names & {"deploy", "reset"}:
            reasons += self.services.program_reasons(options.target)
        if self.device is not None and not reasons:
            reasons += self.permissions(steps)
        return reasons

    def permissions(self, steps: list[dict[str, Any]]) -> list[str]:
        """Ask for everything at the start, so that a missing grant does not leave a board half way."""
        reasons = []
        for step in steps:
            try:
                self.authorize(resolve(step, lambda name: self.values.get(name, sample(name))))
            except Refused as error:
                reasons.append(str(error))
        return list(dict.fromkeys(reasons))

    def authorize(self, step: dict[str, Any]) -> None:
        """Refuse the step unless this session may run exactly this operation on these pins now."""
        name = step["do"]
        operation = STEPS[name].operation
        wanted = {operation: sorted(step.get("pins", {}))} if operation else {}
        if name == "send":
            wanted = {SEND_OPERATIONS.get(step["iface"], operation): []}
            if step["iface"] == "UART":
                numbers = step["data"].get("config", {}).get("gpio", {}).values()
                if used := sorted({pin for pin in numbers if pin >= 0}):
                    wanted["gpio"] = used
        for operation, pins in wanted.items():
            if name in ("deploy", "reset"):
                # The programmer always works through the serial port, whatever the transport of the API is.
                assert self.options.device_id is not None
                board_transport(operation, self.options.device_id, self.options.owner, "uart", self.serial_profile, pins)
            else:
                self.open_transport(operation, pins)

    @property
    def serial_profile(self) -> str:
        """With the http transport, --profile names an endpoint."""
        return self.options.profile or "runtime" if self.options.transport == "uart" else "runtime"

    def open_transport(self, operation: str, pins: list[int]) -> Any:
        options = self.options
        assert options.device_id is not None
        return board_transport(operation, options.device_id, options.owner, options.transport, options.profile, pins)[1]

    # Life of a run

    def execute(self) -> dict[str, Any]:
        options, scenario = self.options, self.scenario
        name = options.device_id or "host"
        redactor = Redactor()
        for value in [*self.services.known, str(self.values.get("wifi.password", ""))]:
            redactor.learn_value(value)
        details: dict[str, Any] = {
            "scenario": {key: scenario[key] for key in ("name", "suite", "covers", "sha256")},
            "target": options.target,
            "transport": "http" if self.host else options.transport,
            "device": {"id": name, "board": self.device["board"]} if self.device else None,
            "steps": self.results,
            "notes": [],
        }
        self.run = Run("scenario", f"{scenario['name']}-{name}", redactor, [], details)
        limit = scenario.get("timeout_seconds", 600)
        failed: list[str] = []
        blocked: list[str] = []
        with interruptible() as ignore_interrupts:
            try:
                self.deadline = time.monotonic() + limit
                self.play(self.steps, failed, blocked)
            except KeyboardInterrupt:
                blocked.append("the scenario was interrupted")
            finally:
                ignore_interrupts()
                problems = self.clean()
        if problems:
            blocked += [f"cleanup: {problem}" for problem in problems]
        checks = [item for item in self.results if item["result"] == "pass" and item["evidence"]]
        details["evidence"] = sorted({item["evidence"] for item in checks})
        if not checks and not failed and not blocked:
            blocked.append("no check produced evidence")
        if failed:
            details["known_issues"] = [
                issue for issue in scenario.get("known_issues", []) if options.target in issue["targets"]
            ]
        return self.run.finish(failed, blocked)

    def play(self, steps: list[dict[str, Any]], failed: list[str], blocked: list[str], cleanup: bool = False) -> None:
        for position, step in enumerate(steps, 1):
            label = f"{'cleanup ' if cleanup else ''}step {position} ({step['do']})"
            entry: dict[str, Any] = {"step": label, "result": "pass", "evidence": "", "details": {}}
            if step.get("note"):
                entry["note"] = step["note"]
            self.results.append(entry)
            started = time.monotonic()
            previous, self.log_start = self.log_start, self.run.recorder.lines
            if step["do"] == "expect_log":
                self.log_start = previous
            problems, reason, outcome = blocked, "", "blocked"
            try:
                if started >= self.deadline:
                    raise Failed("the time of the scenario ended before this step")
                resolved = resolve(step, self.value)
                if self.device is not None and STEPS[step["do"]].operation not in {"", *lab.READ_OPERATIONS}:
                    # A grant, a pin, or the lease can have changed since the start.
                    self.authorize(resolved)
                getattr(self, f"do_{step['do']}")(resolved, entry["details"])
                self.check_program()
                if time.monotonic() >= self.deadline:
                    raise Failed("the time of the scenario ended during this step")
                entry["evidence"] = self.evidence(step["do"])
            except (Refused, Invalid, fixtures.FixtureError, OSError) as error:
                reason = str(error)
            except Failed as error:
                problems, reason, outcome = failed, str(error), "fail"
            except ClientError as error:
                problems, reason, outcome = failed, f"the device did not complete the request: {error}", "fail"
            except KeyboardInterrupt:
                entry["result"] = "blocked"
                raise
            finally:
                entry["seconds"] = round(time.monotonic() - started, 1)
            if reason:
                entry["result"] = outcome
                entry["reason"] = self.run.redactor.text(reason)
                problems.append(f"{label}: {reason}")
                if not cleanup:
                    return

    def evidence(self, name: str) -> str:
        if name.startswith("gpio_") and self.options.target not in ESP_TARGETS:
            return "simulated"
        return STEPS[name].evidence

    def value(self, name: str) -> Any:
        if name not in self.values:
            raise Refused(f"${{{name}}} has no value yet")
        return self.values[name]

    def clean(self) -> list[str]:
        """Undo everything this run started. Each part runs even if another one fails."""
        self.deadline = time.monotonic() + CLEANUP_SECONDS
        problems: list[str] = []

        def attempt(action: Callable[[], Any]) -> None:
            try:
                action()
            except Exception as error:  # noqa: BLE001 - the parts that follow have to run after any error
                problems.append(str(error) or type(error).__name__)

        # Without any of these, the run ended before there was something to undo.
        if self.session is not None or self.touched or self.fixtures:
            attempt(lambda: self.play(self.cleanup_steps, problems, problems, cleanup=True))
        attempt(self.disconnect)
        for item in self.fixtures.values():
            attempt(lambda item=item: fixtures.stop(item["id"], self.owner))  # type: ignore[misc]
        if self.program is not None:
            attempt(self.program.stop)
        if self.device is not None and self.touched:
            # What was sent through the API stays in memory until a restart.
            if "reset" in lab.granted_operations(self.device):
                attempt(lambda: self.program_board("reset", {}))
            else:
                self.run.details["notes"].append("the board keeps the settings of this run: reset is not granted")
        return problems

    @property
    def owner(self) -> str:
        return self.options.owner or "scenario"

    # Helpers

    def remaining(self, wanted: float) -> float:
        return max(0.1, min(wanted, self.deadline - time.monotonic()))

    def pause(self, seconds: float) -> None:
        """Wait while the log of the device is still collected."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if self.session is not None and self.session.opened and not self.session.client.transport.request_reply:
                self.session.client.poll(min(left, 0.2))
                self.session.client.take_logs()
            else:
                time.sleep(min(left, 0.2))
            self.check_program()

    def until(self, within: float, attempt: Callable[[], str]) -> None:
        """Repeat until the attempt returns no complaint."""
        end = time.monotonic() + (self.remaining(within) if within else 0)
        while complaint := attempt():
            if time.monotonic() >= end:
                raise Failed(complaint + (f" after {within} s" if within else ""))
            self.pause(0.3)

    def check_program(self) -> None:
        if self.program is not None and (code := self.program.process.poll()) is not None:
            raise Failed(f"the program ended by itself with exit code {code}")

    def current(self) -> Session:
        if self.session is None:
            raise Refused("no firmware is running yet: a deploy step must come first")
        return self.session

    def fixture(self, name: str) -> dict[str, Any]:
        if name not in self.fixtures:
            raise Refused(f"fixture {name} is not running")
        return self.fixtures[name]

    def connect(self, transport: Any) -> None:
        client = CiotClient(transport, self.protocol, ciot_control.REQUEST_SECONDS)
        client.redactor = self.run.redactor
        session = Session(client, self.run, self.device)
        # Opening the port can restart the board.
        self.run.recorder.requested_boots += 1
        try:
            # A board on the network has to join it first.
            session.wait(ciot_control.RESTART_SECONDS if configuration(self.options) else ciot_control.CONNECT_SECONDS)
        except ClientError as error:
            session.close()
            self.check_program()
            raise Failed(f"the firmware did not answer: {error}") from error
        except BaseException:
            session.close()
            raise
        self.session = session

    def disconnect(self) -> None:
        session, self.session = self.session, None
        if session is not None:
            session.close()

    def running_build(self) -> str:
        return self.run.details.get("firmware", {}).get("build_id", "")

    def load_manifest(self) -> dict[str, Any]:
        try:
            self.manifest = json.loads(manifest_path(self.options).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise Refused("the testbench was not built yet") from None
        self.run.details["source"] = self.manifest["source"]
        self.run.details["build_id"] = self.manifest.get("build_id", "")
        return self.manifest

    def program_board(self, operation: str, details: dict[str, Any]) -> None:
        assert self.options.device_id is not None
        self.disconnect()
        summary = self.services.operate(
            operation, self.options.device_id, self.owner, self.serial_profile, manifest_path(self.options)
        )
        details["bundle"] = summary.get("bundle", "")
        if summary["result"] != "pass":
            error = Failed if summary["result"] == "fail" else Refused
            raise error(f"{operation}: {'; '.join(summary['reasons'])}")

    # Steps

    def do_build(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        target = self.options.target
        if self.options.reuse_build and not step.get("fresh") and self.reusable():
            details["reused"] = True
        else:
            manifest = self.services.build(
                target, TESTBENCH[target], self.remaining(MAX_SECONDS), configuration(self.options)
            )
            if manifest["result"] != "pass":
                error = Failed if manifest["result"] == "fail" else Refused
                raise error(f"the build did not pass: {'; '.join(manifest['reasons'])} (see {manifest.get('log', 'no log')})")
        details["build_id"] = self.load_manifest()["build_id"]

    def reusable(self) -> bool:
        """A build of uncommitted changes is never reused: nothing tells whether they are still the same."""
        try:
            manifest = json.loads(manifest_path(self.options).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        now = self.services.repository()
        source = manifest.get("source", {})
        return manifest.get("result") == "pass" and not now["dirty"] and all(source.get(key) == now[key] for key in ("path", "commit", "dirty"))

    def do_deploy(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        manifest = self.load_manifest()
        self.disconnect()
        if self.host:
            self.start_program(manifest)
        else:
            self.flash(manifest, details)
        self.require_build(manifest)

    def start_program(self, manifest: dict[str, Any]) -> None:
        if self.program is not None:
            raise Refused("the program is already running")
        address = urllib.parse.urlsplit(HOST_URL)
        if fixtures.reachable(str(address.hostname), address.port or 80):
            raise Refused(f"another program already uses port {address.port}")
        names = [Path(item["path"]).stem for item in manifest["artifacts"] if item["role"] == "program"]
        try:
            program = find_program(manifest_path(self.options), self.options.target, names[0])[1]
        except ValueError as error:
            raise Refused(str(error)) from error
        self.program = HostProgram(self.run, program)
        self.connect(HttpTransport(HOST_URL))

    def flash(self, manifest: dict[str, Any], details: dict[str, Any]) -> None:
        if self.options.reuse_build and manifest.get("build_id"):
            try:
                self.connect(self.open_transport("read", []))
            except Failed:
                pass
            if self.running_build() == manifest["build_id"]:
                details["already_on_board"] = True
                return
        first, self.touched = not self.touched, True
        self.program_board("flash", details)
        if first and (faults := self.run.recorder.forget_faults()):
            # The log shows them, but they belong to the image that was on the board before.
            details["faults_of_previous_firmware"] = faults
        self.connect(self.open_transport("read", []))

    def require_build(self, manifest: dict[str, Any]) -> None:
        running, wanted = self.running_build(), manifest.get("build_id", "")
        if not running or not wanted:
            raise Refused("the firmware does not report a build ID, so the image under test is unknown")
        if running != wanted:
            raise Failed(f"build {running} is running, not {wanted}")

    def do_check_build(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        """Connect again and require the last built image, for example after an update over the air."""
        manifest = self.load_manifest()
        session = self.current()

        def attempt() -> str:
            try:
                if not session.opened and session.client.transport.kind == "uart":
                    # Opening the port can restart the board.
                    self.run.recorder.requested_boots += 1
                session.wait(0)
            except ClientError as error:
                return f"the firmware does not answer: {error}"
            running = self.running_build()
            details["running"] = running
            return "" if running == manifest["build_id"] else f"build {running or 'unknown'} is running, not {manifest['build_id']}"

        self.until(step.get("within", 0), attempt)

    def do_read(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        def attempt() -> str:
            try:
                return self.request(step, DATA_TYPES[step["data"]], REQUEST_SECONDS, details)
            except (DeviceBusy, ClientError) as error:
                if step.get("within"):
                    return f"the device did not complete the request: {error}"
                raise

        with self.client_for(step) as self.other:
            self.until(step.get("within", 0), attempt)

    def do_send(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.touched = True
        if step["iface"] in ("OTA", "DFU"):
            # The update ends with a restart.
            self.run.recorder.requested_boots += 1
        message = fill(self.protocol.MsgData(), {step["iface"].lower(): step["data"]})
        with self.client_for(step) as self.other:
            if complaint := self.request(step, message, step.get("seconds", REQUEST_SECONDS), details):
                raise Failed(complaint)

    @contextmanager
    def client_for(self, step: dict[str, Any]) -> Iterator[CiotClient | None]:
        """Yield a client on the MQTT topics of the device, or None for the usual connection."""
        via = step.get("via")
        if not via:
            yield None
            return
        fixture = self.fixture(via["fixture"])
        transport = MqttTransport(fixture["bind"], via["pub"], via["sub"], fixture["port"])
        client = CiotClient(transport, self.protocol, REQUEST_SECONDS)
        client.redactor = self.run.redactor
        with client:
            yield client

    def request(self, step: dict[str, Any], request: Any, seconds: float, details: dict[str, Any]) -> str:
        """Send one request and return what is wrong with the answer."""
        iface = self.protocol.IfaceType.Value(f"IFACE_TYPE_{step['iface']}")
        response = self.current().exchange(iface, request, self.remaining(seconds), self.other)
        details["error"] = response.error_name
        if "expect_error" in step:
            return "" if response.error_name == step["expect_error"] else f"{step['iface']} answered {response.error_name}, not {step['expect_error']}"
        if not response.ok:
            return f"{step['iface']} answered {response.error_name}"
        name = step["iface"].lower()
        data = response.message.data
        expected = step.get("expect", {})
        if expected and not data.HasField(name):
            return f"the answer has no {name} data"
        found = {path: field_value(getattr(data, name), path) for path in expected}
        details["found"] = {path: self.run.redactor.text(shown(value)) for path, value in found.items()}
        wrong = [f"{path} is {shown(value)}, expected {expected[path]}" for path, value in found.items() if not matches(value, expected[path])]
        return "; ".join(wrong)

    def do_flood(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        """Send reads over MQTT without waiting for an answer: the device publishes one for each that it takes."""
        session = self.current()
        iface = self.protocol.IfaceType.Value(f"IFACE_TYPE_{step['iface']}")
        if iface not in session.ids:
            raise Refused(f"the firmware has no {step['iface']} interface")
        with self.client_for(step) as client:
            assert client is not None
            for number in range(1, step["count"] + 1):
                request = self.protocol.Msg(
                    id=number,
                    iface=self.protocol.IfaceInfo(id=session.ids[iface], type=iface),
                    data=self.protocol.MsgData(get_data=self.protocol.GetData(type=DATA_TYPES[step["data"]])),
                )
                client.transport.send(request.SerializeToString(), REQUEST_SECONDS)
                self.pause(self.remaining(FLOOD_PAUSE))

    def do_burst(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        """Send the same read on many connections at once. Every answer must be right or say busy."""
        session = self.current()
        transport = session.client.transport
        if step.get("over"):
            host, port, path = self.board_address(step["over"]), step["port"], urllib.parse.urlsplit(HOST_URL).path
        elif isinstance(transport, HttpTransport):
            address = urllib.parse.urlsplit(transport.url)
            host, port, path = str(address.hostname), address.port or 80, address.path
        else:
            raise Refused("burst needs the http transport, or over")
        iface = self.protocol.IfaceType.Value(f"IFACE_TYPE_{step['iface']}")
        if iface not in session.ids:
            raise Refused(f"the firmware has no {step['iface']} interface")
        barrier = threading.Barrier(step["count"])
        answers: list[str] = []

        def ask(number: int) -> None:
            request = self.protocol.Msg(
                id=number,
                iface=self.protocol.IfaceInfo(id=session.ids[iface], type=iface),
                data=self.protocol.MsgData(get_data=self.protocol.GetData(type=DATA_TYPES[step["data"]])),
            )
            connection = http.client.HTTPConnection(host, port, timeout=REQUEST_SECONDS)
            try:
                connection.connect()
                barrier.wait(REQUEST_SECONDS)
                connection.request("POST", path, request.SerializeToString())
                answer = connection.getresponse()
                body = answer.read()
                if answer.status == 503:
                    answers.append("busy" if answer.getheader("Retry-After") else "503 without Retry-After")
                elif answer.status != 200:
                    answers.append(f"HTTP {answer.status}")
                else:
                    message = self.protocol.Msg.FromString(body)
                    answers.append("ok" if message.id == number and message.error == 0 else f"answer to request {message.id}, error {message.error}")
            except Exception as error:  # noqa: BLE001 - a thread has to report whatever happened
                answers.append(type(error).__name__)
            finally:
                connection.close()

        threads = [threading.Thread(target=ask, args=(1000 + index,), daemon=True) for index in range(step["count"])]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(4 * REQUEST_SECONDS)
        counts = details["answers"] = {name: answers.count(name) for name in sorted(set(answers))}
        if other := sorted(set(answers) - {"ok", "busy"}):
            raise Failed(f"unexpected answers: {', '.join(other)}")
        if len(answers) != step["count"]:
            raise Failed(f"{step['count'] - len(answers)} requests got no answer")
        if counts.get("ok", 0) < step.get("min_ok", 0):
            raise Failed(f"{counts.get('ok', 0)} answers were ok, expected at least {step['min_ok']}")
        if counts.get("busy", 0) < step.get("min_busy", 0):
            # The firmware did nothing wrong, but the case under test did not happen.
            raise Refused(f"the requests did not collide: {counts.get('busy', 0)} answers were busy, {step['min_busy']} needed")

    def board_address(self, iface: str) -> str:
        response = self.current().exchange(self.protocol.IfaceType.Value(f"IFACE_TYPE_{iface}"), DATA_TYPES["info"], REQUEST_SECONDS, None)
        if not response.ok:
            raise Failed(f"{iface} answered {response.error_name}")
        value = field_value(getattr(response.message.data, iface.lower()), "info.tcp.ip" if iface == "WIFI" else "info.ip")
        if not value or len(value) != 4 or not any(value):
            raise Failed(f"{iface} has no address")
        return str(ipaddress.IPv4Address(value))

    def do_expect_log(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        pattern = re.compile(step["pattern"])

        def attempt() -> str:
            for line, text in list(self.run.recorder.history):
                if line > self.log_start and pattern.search(text):
                    details["line"] = line
                    return ""
            return f"no log line matches {step['pattern']}"

        self.until(step.get("within", 0), attempt)

    def do_gpio_configure(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.touched = True
        pins = {pin: (setting.partition(":")[0], setting.partition(":")[2] or "disabled") for pin, setting in step["pins"].items()}
        ciot_control.configure(self.current(), pins, step.get("blink_ms", ciot_control.BLINK_MS))
        details["pins"] = self.run.details.pop("pins")

    def do_gpio_set(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.touched = True
        ciot_control.set_states(self.current(), step["pins"])
        details["pins"] = self.run.details.pop("pins")

    def do_restart(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.touched = True
        self.run.recorder.requested_boots += 2
        ciot_control.restart(self.current())
        details.update(before=self.run.details.pop("before"), after=self.run.details.pop("after"))

    def do_reset(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.program_board("reset", details)
        self.connect(self.open_transport("read", []))

    def do_fixture_start(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        files = []
        if step.get("serve"):
            files = [self.application()]
        # It ends by itself if this process is killed.
        seconds = min(self.deadline - time.monotonic() + CLEANUP_SECONDS, 3600)
        fixture = fixtures.start(step["kind"], self.owner, self.options.bind, 0, seconds, files)
        self.fixtures[step["id"]] = fixture
        self.values.update({f"{step['id']}.{key}": fixture[name] for key, name in (("url", "url"), ("host", "bind"), ("port", "port"))})
        for served in fixture["files"].values():
            self.values[f"{step['id']}.app_url"] = served["url"]
        details.update(fixture=fixture["id"], events_file=fixture["events_file"])

    def application(self) -> Path:
        artifacts = self.load_manifest()["artifacts"]
        stems = {Path(item["path"]).stem for item in artifacts if item["role"] == "elf"}
        images = [Path(item["path"]) for item in artifacts if item["role"] == "flash" and Path(item["path"]).stem in stems]
        if len(images) != 1:
            raise Refused("the build has no single application image")
        return images[0]

    def do_fixture_set(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        fixtures.change(self.fixture(step["id"])["id"], self.owner, step.get("online"), step.get("faults"))

    def do_fixture_events(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        path = Path(self.fixture(step["id"])["events_file"])
        where = {"event": step["event"], **step.get("where", {})}
        low, high = step.get("min", 0), step.get("max")

        def attempt() -> str:
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            events = [json.loads(line) for line in lines]
            count = details["count"] = sum(all(matches(event.get(key), value) for key, value in where.items()) for event in events)
            if high is not None and count > high:
                raise Failed(f"the fixture saw {count} matching events, expected at most {high}")
            return "" if count >= low else f"the fixture saw {count} matching events, expected at least {low}"

        if not low:
            # Nothing should happen, so the whole time has to pass.
            self.pause(self.remaining(step.get("within", 0.1)))
        self.until(step.get("within", 0), attempt)

    def do_wait(self, step: dict[str, Any], details: dict[str, Any]) -> None:
        self.pause(self.remaining(step["seconds"]))


def scenario_transport(scenario: dict[str, Any], host: bool, options: Options) -> str:
    wanted = scenario.get("transport")
    used = "http" if host else options.transport
    return f"the scenario needs the {wanted} transport, not {used}" if wanted and wanted != used else ""


def run_scenario(scenario: dict[str, Any], options: Options, services: Services) -> dict[str, Any]:
    """Run one checked scenario and return its evidence summary."""
    head = {"scenario": {"name": scenario["name"], "suite": scenario["suite"]}, "target": options.target}
    if options.target not in scenario["targets"]:
        return {"result": "not_applicable", "reasons": [f"the scenario does not cover {options.target}"], **head}
    runner = Runner(scenario, options, services)
    if options.device_id is not None:
        lab.validate_name(options.owner, "owner")
    name = options.device_id or "host"
    try:
        with lab.state_lock(lab.state_path().parent / "locks" / f"scenario-{name}"):
            if options.device_id is not None and options.device_id not in lab.load_state(lab.state_path())["devices"]:
                raise Refused(f"unknown device {options.device_id}")
            with lease(options.device_id, options.owner, scenario.get("timeout_seconds", 600)):
                if reasons := runner.preflight():
                    return {"result": "blocked", "reasons": reasons, **head}
                return runner.execute()
    except Refused as error:
        return {**refused("scenario", f"{scenario['name']}-{name}", str(error), services.known), **head}
    except OSError as error:
        # For example, another run holds the lock. The evidence folder may be the part that does not work.
        return {"result": "blocked", "reasons": [str(error)], **head}
