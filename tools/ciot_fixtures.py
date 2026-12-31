#!/usr/bin/env python3
"""Controlled HTTP and MQTT peers for device tests, each in its own background process."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_state as lab  # noqa: E402
from ciot_build import WIFI_SETTINGS  # noqa: E402
from ciot_client import Redactor  # noqa: E402

LOOPBACK = "127.0.0.1"
START_SECONDS = 15
MAX_BODY = 1024 * 1024
MAX_PACKET = 256 * 1024
MAX_EVENTS = 10000
FAULTS = {"http": {"delay", "status", "truncate", "drop", "count"}, "mqtt": {"mute", "hold", "stall"}}
# Small, so that a client that is not read notices it after a few kilobytes.
MQTT_RECEIVE_BUFFER = 4096
USERNAME, PASSWORD = "CIOT_TEST_MQTT_USERNAME", "CIOT_TEST_MQTT_PASSWORD"


class FixtureError(Exception):
    pass


def wifi_credentials(source: Path) -> tuple[str, str] | None:
    """Return the SSID and password of the test network from the untracked settings of ciot_c."""
    try:
        text = (source / WIFI_SETTINGS).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    values = dict(re.findall(r'^\s*#define\s+EXAMPLE_WIFI_STA_(SSID|PASSWORD)\s+"([^"\n]*)"', text, re.MULTILINE))
    return (values["SSID"], values.get("PASSWORD", "")) if values.get("SSID") else None


# Server process


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    # On Windows this option would let two servers share the port.
    allow_reuse_address = os.name != "nt"

    def __init__(self, address: tuple[str, int], handler: Any, service: Any) -> None:
        self.service = service
        self.connections: set[Any] = set()
        self.closed = False
        super().__init__(address, handler, bind_and_activate=False)
        try:
            if size := getattr(service, "receive_buffer", 0):
                # Accepted connections inherit it, but only when it is set before the server listens.
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, size)
            self.server_bind()
            self.server_activate()
        except BaseException:
            self.server_close()
            raise

    def process_request(self, request: Any, client_address: Any) -> None:
        self.connections.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request: Any) -> None:
        self.connections.discard(request)
        super().shutdown_request(request)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A peer that goes away is normal in these tests.
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)

    def close(self) -> None:
        self.closed = True
        self.shutdown()
        self.server_close()
        for connection in list(self.connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Service:
    """The peer that devices talk to. It can go offline and come back on the same port."""

    handler: Any = None

    def __init__(self, config: dict[str, Any], events: Path) -> None:
        self.config = config
        self.port = config["port"]
        self.lock = threading.RLock()
        self.faults: dict[str, Any] = {}
        self.counts: dict[str, int] = {}
        self._events = events
        self._server: Server | None = None
        # Clients choose their IDs, topics, and paths, and some put a credential in them.
        self.redactor = Redactor()
        if config.get("credentials"):
            self.redactor.learn_value(config["credentials"][1])

    @property
    def online(self) -> bool:
        return self._server is not None

    def resume(self) -> None:
        with self.lock:
            if self._server is None:
                self._server = Server((self.config["bind"], self.port), self.handler, self)
                self.port = self._server.server_address[1]
                threading.Thread(target=self._server.serve_forever, args=(0.1,), daemon=True).start()

    def pause(self) -> None:
        with self.lock:
            server, self._server = self._server, None
        if server is not None:
            server.close()

    def set_faults(self, faults: dict[str, Any]) -> None:
        with self.lock:
            self.faults = dict(faults)

    def take_fault(self) -> dict[str, Any]:
        with self.lock:
            fault = dict(self.faults)
            if "count" in self.faults:
                self.faults["count"] -= 1
                if self.faults["count"] <= 0:
                    self.faults = {}
            return fault

    def record(self, event: str, **values: Any) -> None:
        with self.lock:
            self.counts[event] = self.counts.get(event, 0) + 1
            if sum(self.counts.values()) > MAX_EVENTS:
                return
            shown = {key: self.redactor.text(value) if isinstance(value, str) else value for key, value in values.items()}
            entry = {"at": datetime.now(timezone.utc).isoformat(), "event": event, **shown}
            with self._events.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, sort_keys=True) + "\n")

    def served(self) -> dict[str, dict[str, Any]]:
        """Describe the files that this fixture holds in memory."""
        return {}

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {"online": self.online, "faults": self.faults, "events": self.counts}


class HttpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *_: Any) -> None:
        pass

    def answer(self) -> None:
        service = self.server.service  # type: ignore[attr-defined]
        length = self.headers.get("Content-Length", "0")
        if self.headers.get("Transfer-Encoding") or not length.isdigit() or int(length) > MAX_BODY:
            self.send_error(413 if length.isdigit() and int(length) > MAX_BODY else 411)
            self.close_connection = True
            return
        body = self.rfile.read(int(length))
        fault = service.take_fault()
        path = urllib.parse.urlsplit(self.path).path
        status, content = 200, body or b"ok\n"
        if path.startswith("/files/"):
            name = urllib.parse.unquote(path.removeprefix("/files/"))
            status, content = (200, service.files[name]) if name in service.files else (404, b"")
        status = fault.get("status", status)
        if status in (204, 304):
            content = b""
        service.record(
            "request",
            method=self.command,
            path=path,
            body_bytes=len(body),
            body_sha256=hashlib.sha256(body).hexdigest(),
            status=0 if fault.get("drop") else status,
            fault={key: value for key, value in fault.items() if key != "count"},
        )
        time.sleep(fault.get("delay", 0))
        if fault.get("drop"):
            self.close_connection = True
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        if status != 204:
            self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if fault.get("truncate"):
            content = content[: len(content) // 2]
            self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(content)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = answer


class HttpService(Service):
    handler = HttpHandler

    def __init__(self, config: dict[str, Any], events: Path) -> None:
        super().__init__(config, events)
        # Kept in memory, so a new build cannot change an image that is being tested.
        self.files = {name: Path(path).read_bytes() for name, path in config["files"].items()}

    def served(self) -> dict[str, dict[str, Any]]:
        return {
            name: {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            for name, content in self.files.items()
        }


def text_field(data: bytes, offset: int) -> tuple[bytes, int]:
    size = int.from_bytes(data[offset : offset + 2], "big")
    end = offset + 2 + size
    if offset + 2 > len(data) or end > len(data):
        raise ValueError("field is longer than its packet")
    return data[offset + 2 : end], end


def topic_matches(pattern: str, topic: str) -> bool:
    if topic.startswith("$") and pattern[:1] in ("+", "#"):
        return False
    levels, names = pattern.split("/"), topic.split("/")
    for index, level in enumerate(levels):
        if level == "#":
            return True
        if index >= len(names) or level not in ("+", names[index]):
            return False
    return len(levels) == len(names)


class MqttHandler(socketserver.BaseRequestHandler):
    """One MQTT 3.1.1 client. Sessions are never kept after the connection ends."""

    def setup(self) -> None:
        self.service: MqttService = self.server.service  # type: ignore[attr-defined]
        self.client_id = ""
        self.subscriptions: dict[str, int] = {}
        self.will: tuple[str, bytes, int, bool] | None = None
        self.accepted = False
        self.clean = False
        self.closed_by = "client"
        self.replaced = False
        self._send_lock = threading.Lock()
        self._packet_id = 0
        self._received: set[int] = set()

    def handle(self) -> None:
        self.request.settimeout(10)
        try:
            kind, _, data = self.read_packet()
            if kind != 1 or not self.connect(data):
                return
            while self.packet(*self.read_packet()):
                self.stall()
            self.clean = True
            self.hold()
            self.closed_by = "broker"
        except (ValueError, IndexError) as error:
            self.closed_by = "broker"
            self.service.record("protocol_error", client_id=self.client_id, reason=str(error))
        except TimeoutError:
            self.closed_by = "broker"
        except OSError:
            pass

    def stall(self) -> None:
        """Leave what this client sends in the network buffers, so that its writes block when they are full."""
        while self.service.faults.get("stall") == self.client_id and not self.server.closed:  # type: ignore[attr-defined]
            time.sleep(0.05)

    def hold(self) -> None:
        """After the goodbye, leave the connection open until the fault ends or the client closes it."""
        self.service.remove(self)
        self.request.settimeout(0.1)
        # Windows does not wake a waiting recv() when this side shuts the connection down.
        while self.service.faults.get("hold") and not self.server.closed:  # type: ignore[attr-defined]
            try:
                if not self.request.recv(4096):
                    raise ConnectionError("closed by the client")
            except TimeoutError:
                pass

    def finish(self) -> None:
        if not self.accepted:
            return
        self.service.remove(self)
        closed_by = "broker" if self.replaced or self.server.closed else self.closed_by  # type: ignore[attr-defined]
        self.service.record("disconnect", client_id=self.client_id, clean=self.clean, closed_by=closed_by)
        if self.will is not None and not self.clean:
            self.service.route(*self.will)

    def read_exactly(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.request.recv(size - len(data))
            if not chunk:
                raise ConnectionError("closed by the client")
            data += chunk
        return data

    def read_packet(self) -> tuple[int, int, bytes]:
        header = self.read_exactly(1)[0]
        size = 0
        for shift in (0, 7, 14, 21):
            digit = self.read_exactly(1)[0]
            size |= (digit & 0x7F) << shift
            if not digit & 0x80:
                break
        else:
            raise ValueError("invalid packet length")
        if size > MAX_PACKET:
            raise ValueError("packet is too large")
        return header >> 4, header & 0x0F, self.read_exactly(size)

    def send(self, header: int, data: bytes) -> None:
        if self.service.faults.get("mute"):
            return
        size, length = len(data), bytearray()
        while True:
            size, digit = divmod(size, 128)
            length.append(digit | (0x80 if size else 0))
            if not size:
                break
        with self._send_lock:
            self.request.sendall(bytes([header]) + length + data)

    def connect(self, data: bytes) -> bool:
        name, offset = text_field(data, 0)
        level, flags = data[offset], data[offset + 1]
        keep_alive = int.from_bytes(data[offset + 2 : offset + 4], "big")
        offset += 4
        if name != b"MQTT" or level != 4:
            self.send(0x20, b"\x00\x01")
            return False
        client_id, offset = text_field(data, offset)
        self.client_id = client_id.decode() or f"anonymous-{secrets.token_hex(4)}"
        will = None
        if flags & 0x04:
            topic, offset = text_field(data, offset)
            payload, offset = text_field(data, offset)
            will = (topic.decode(), payload, flags >> 3 & 3, bool(flags & 0x20))
        username = password = b""
        if flags & 0x80:
            username, offset = text_field(data, offset)
        if flags & 0x40:
            password, offset = text_field(data, offset)
        expected = self.service.config.get("credentials")
        if expected:
            valid = secrets.compare_digest(username, expected[0].encode())
            if not (secrets.compare_digest(password, expected[1].encode()) and valid):
                self.service.record("refused", client_id=self.client_id)
                self.send(0x20, b"\x00\x05")
                return False
        self.will = will
        self.accepted = True
        self.request.settimeout(keep_alive * 1.5 or None)
        self.service.add(self)
        self.service.record("connect", client_id=self.client_id, keep_alive=keep_alive, will=will is not None)
        self.send(0x20, b"\x00\x00")
        return True

    def packet(self, kind: int, flags: int, data: bytes) -> bool:
        """Handle one packet. Return False when the client says goodbye."""
        if kind == 14:
            return False
        muted = bool(self.service.faults.get("mute"))
        if kind == 3:
            self.publish(flags, data, muted)
        elif muted:
            pass
        elif kind == 6:
            self._received.discard(int.from_bytes(data[:2], "big"))
            self.send(0x70, data[:2])
        elif kind == 8:
            self.subscribe(data)
        elif kind == 10:
            offset = 2
            while offset < len(data):
                pattern, offset = text_field(data, offset)
                self.subscriptions.pop(pattern.decode(), None)
            self.send(0xB0, data[:2])
        elif kind == 12:
            self.send(0xD0, b"")
        elif kind not in (4, 5, 7):
            raise ValueError(f"unexpected packet type {kind}")
        return True

    def publish(self, flags: int, data: bytes, muted: bool) -> None:
        qos = flags >> 1 & 3
        topic_bytes, offset = text_field(data, 0)
        topic = topic_bytes.decode()
        if qos == 3 or not topic or "+" in topic or "#" in topic:
            raise ValueError("invalid PUBLISH")
        packet_id = data[offset : offset + 2] if qos else b""
        payload = data[offset + len(packet_id) :]
        self.service.record(
            "publish",
            client_id=self.client_id,
            topic=topic,
            qos=qos,
            retain=bool(flags & 1),
            duplicate=bool(flags & 8),
            bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            muted=muted,
        )
        if muted:
            return
        number = int.from_bytes(packet_id, "big")
        if qos < 2 or number not in self._received:
            self.service.route(topic, payload, qos, bool(flags & 1))
        if qos == 1:
            self.send(0x40, packet_id)
        elif qos == 2:
            self._received.add(number)
            self.send(0x50, packet_id)

    def subscribe(self, data: bytes) -> None:
        offset, granted, patterns = 2, bytearray(), []
        while offset < len(data):
            pattern, offset = text_field(data, offset)
            qos = min(data[offset], 1)
            offset += 1
            self.subscriptions[pattern.decode()] = qos
            granted.append(qos)
            patterns.append(pattern.decode())
            self.service.record("subscribe", client_id=self.client_id, topic=patterns[-1], qos=qos)
        self.send(0x90, data[:2] + granted)
        for topic, (payload, qos) in self.service.retained_messages():
            if any(topic_matches(pattern, topic) for pattern in patterns):
                self.deliver(topic, payload, qos, True)

    def deliver(self, topic: str, payload: bytes, qos: int, retain: bool = False) -> None:
        granted = [value for pattern, value in list(self.subscriptions.items()) if topic_matches(pattern, topic)]
        if not granted:
            return
        qos = min(qos, max(granted))
        name = topic.encode()
        packet_id = b""
        if qos:
            with self._send_lock:
                self._packet_id = self._packet_id % 65535 + 1
                packet_id = self._packet_id.to_bytes(2, "big")
        try:
            self.send(0x30 | qos << 1 | retain, len(name).to_bytes(2, "big") + name + packet_id + payload)
        except OSError:
            # Its own thread notices the lost connection.
            pass


class MqttService(Service):
    handler = MqttHandler
    receive_buffer = MQTT_RECEIVE_BUFFER

    def __init__(self, config: dict[str, Any], events: Path) -> None:
        super().__init__(config, events)
        self._clients: dict[str, MqttHandler] = {}
        self._retained: dict[str, tuple[bytes, int]] = {}

    def add(self, client: MqttHandler) -> None:
        with self.lock:
            previous = self._clients.get(client.client_id)
            self._clients[client.client_id] = client
        if previous is not None:
            previous.replaced = True
            try:
                previous.request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def remove(self, client: MqttHandler) -> None:
        with self.lock:
            if self._clients.get(client.client_id) is client:
                del self._clients[client.client_id]

    def retained_messages(self) -> list[tuple[str, tuple[bytes, int]]]:
        with self.lock:
            return list(self._retained.items())

    def route(self, topic: str, payload: bytes, qos: int, retain: bool) -> None:
        with self.lock:
            if retain and payload:
                self._retained[topic] = (payload, qos)
            elif retain:
                self._retained.pop(topic, None)
            clients = list(self._clients.values())
        for client in clients:
            client.deliver(topic, payload, qos)

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {**super().status(), "clients": sorted(self.redactor.text(name) for name in self._clients)}


class ControlHandler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *_: Any) -> None:
        pass

    def do_POST(self) -> None:
        service, token, stopped = self.server.service  # type: ignore[attr-defined]
        if not secrets.compare_digest(self.headers.get("X-Fixture-Token", ""), token):
            self.send_error(403)
            return
        command = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", "0")), 4096)) or b"{}")
        error = ""
        try:
            if "faults" in command:
                service.set_faults(command["faults"])
            if command.get("online") is False:
                service.pause()
            elif command.get("online"):
                service.resume()
        except OSError as problem:
            error = str(problem)
        content = json.dumps({**service.status(), "error": error}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)
        if command.get("stop"):
            stopped.set()


def serve() -> int:
    """Entry point of the background process. The settings come from stdin because they can hold credentials."""
    config = json.loads(sys.stdin.read())
    folder = Path(config["folder"])
    token, stopped = secrets.token_hex(16), threading.Event()
    kinds: dict[str, type[Service]] = {"http": HttpService, "mqtt": MqttService}
    try:
        service = kinds[config["kind"]](config, folder / "events.jsonl")
    except OSError as error:
        print(f"cannot read a file: {error}", flush=True)
        return 1
    try:
        service.resume()
    except OSError as error:
        print(f"cannot listen on {config['bind']}:{config['port']}: {error}", flush=True)
        return 1
    control = Server((LOOPBACK, 0), ControlHandler, (service, token, stopped))
    threading.Thread(target=control.serve_forever, args=(0.1,), daemon=True).start()
    record = {
        "id": config["id"],
        "kind": config["kind"],
        "owner": config["owner"],
        "bind": config["bind"],
        "port": service.port,
        "authentication": bool(config.get("credentials")),
        "files": service.served(),
        "expires_at": time.time() + config["seconds"],
        "control": control.server_address[1],
        "token": token,
    }
    temporary = folder / "fixture.tmp"
    temporary.touch(mode=0o600)
    temporary.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temporary, folder / "fixture.json")
    stopped.wait(config["seconds"])
    (folder / "fixture.json").unlink(missing_ok=True)
    service.pause()
    control.close()
    return 0


# Session side


def fixtures_path() -> Path:
    return lab.state_path().parent / "fixtures"


def start(kind: str, owner: str, bind: str, port: int, seconds: float, files: list[Path]) -> dict[str, Any]:
    lab.validate_name(owner, "owner")
    if ipaddress.IPv4Address(bind).is_unspecified:
        raise FixtureError("a fixture must listen on one address, not on all of them")
    names = set()
    for path in files:
        if not path.is_file():
            raise FixtureError(f"file not found: {path}")
        if path.name in names:
            raise FixtureError(f"two files are named {path.name}")
        names.add(path.name)
    credentials = [os.environ.get(USERNAME, ""), os.environ.get(PASSWORD, "")]
    fixture_id = f"{kind}-{secrets.token_hex(4)}"
    folder = fixtures_path() / fixture_id
    folder.mkdir(parents=True)
    config = {
        "id": fixture_id,
        "kind": kind,
        "owner": owner,
        "bind": bind,
        "port": port,
        "seconds": seconds,
        "folder": str(folder),
        "files": {path.name: str(path.resolve()) for path in files},
        "credentials": credentials if kind == "mqtt" and credentials[0] else None,
    }
    environment = {key: value for key, value in os.environ.items() if key not in (USERNAME, PASSWORD)}
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with (folder / "server.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve())],
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=log,
            cwd=folder,
            env=environment,
            creationflags=flags,
            start_new_session=os.name != "nt",
        )
    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps(config).encode())
        process.stdin.close()
        deadline = time.monotonic() + START_SECONDS
        while not (folder / "fixture.json").exists():
            if process.poll() is not None or time.monotonic() > deadline:
                lines = (folder / "server.log").read_text(encoding="utf-8", errors="replace").splitlines()
                raise FixtureError(lines[-1] if lines else "the fixture did not start in time")
            time.sleep(0.05)
        started = describe(read_record(fixture_id))
    except BaseException:
        # An interruption counts too: nobody else knows this process yet.
        process.kill()
        process.wait()
        shutil.rmtree(folder, ignore_errors=True)
        raise
    # The fixture outlives this command on purpose.
    process.returncode = 0
    return started


def read_record(fixture_id: str) -> dict[str, Any]:
    path = fixtures_path() / lab.validate_name(fixture_id, "fixture id") / "fixture.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FixtureError(f"fixture {fixture_id} is not running") from None


def control(record: dict[str, Any], command: dict[str, Any]) -> dict[str, Any] | None:
    """Send a command to a fixture. Return None when its process is gone."""
    request = urllib.request.Request(
        f"http://{LOOPBACK}:{record['control']}/",
        data=json.dumps(command).encode(),
        headers={"X-Fixture-Token": record["token"]},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        # Another program uses the port now, or the record is not from this fixture.
        error.close()
        return None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def reachable(host: str, port: int) -> bool:
    try:
        # Both ends are on this host. Windows retries a refused connection until the timeout.
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def describe(record: dict[str, Any], state: dict[str, Any] | None = None) -> dict[str, Any]:
    state = state or control(record, {})
    result = {key: value for key, value in record.items() if key not in ("token", "control")}
    folder = fixtures_path() / record["id"]
    scheme = record["kind"]
    result["url"] = f"{scheme}://{record['bind']}:{record['port']}"
    result["files"] = {
        name: {**details, "url": f"{result['url']}/files/{urllib.parse.quote(name)}"}
        for name, details in record["files"].items()
    }
    result["expires_at"] = datetime.fromtimestamp(record["expires_at"], timezone.utc).isoformat()
    result["events_file"] = str(folder / "events.jsonl")
    if state is None:
        return {**result, "health": "lost"}
    answers = state["online"] and reachable(record["bind"], record["port"])
    result["health"] = "ok" if answers else "failed" if state["online"] else "paused"
    return {**result, **state}


def status(fixture_id: str | None) -> list[dict[str, Any]]:
    if fixture_id:
        return [describe(read_record(fixture_id))]
    results = []
    for path in sorted(fixtures_path().glob("*/fixture.json")):
        try:
            results.append(describe(read_record(path.parent.name)))
        except FixtureError:
            # It ended between the listing and the read.
            continue
    return results


def owned_record(fixture_id: str, owner: str) -> dict[str, Any]:
    record = read_record(fixture_id)
    if record["owner"] != owner:
        raise FixtureError(f"fixture {fixture_id} belongs to {record['owner']}")
    return record


def change(fixture_id: str, owner: str, online: bool | None, faults: dict[str, Any] | None) -> dict[str, Any]:
    record = owned_record(fixture_id, owner)
    if unknown := set(faults or {}) - FAULTS[record["kind"]]:
        raise FixtureError(f"{record['kind']} fixtures do not support: {', '.join(sorted(unknown))}")
    command: dict[str, Any] = {}
    if online is not None:
        command["online"] = online
    if faults is not None:
        command["faults"] = faults
    state = control(record, command)
    if state is None:
        raise FixtureError(f"fixture {fixture_id} does not answer")
    if state["error"]:
        raise FixtureError(state["error"])
    return describe(record, state)


def stop(fixture_id: str, owner: str) -> dict[str, Any]:
    record = owned_record(fixture_id, owner)
    folder = fixtures_path() / fixture_id
    state = control(record, {"stop": True})
    path = folder / "fixture.json"
    if state is None:
        # Nothing is killed by process ID: the ID could belong to another program by now.
        path.unlink(missing_ok=True)
    deadline = time.monotonic() + 10
    while path.exists() or (state and reachable(record["bind"], record["port"])):
        if time.monotonic() > deadline:
            raise FixtureError(f"fixture {fixture_id} did not stop")
        time.sleep(0.05)
    return {
        "id": fixture_id,
        "stopped": True,
        "was_running": state is not None,
        "events": state["events"] if state else {},
        "events_file": str(folder / "events.jsonl"),
    }


if __name__ == "__main__":
    raise SystemExit(serve())
