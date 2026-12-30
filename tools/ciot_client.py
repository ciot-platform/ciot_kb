#!/usr/bin/env python3
"""CIOT protocol client for host tools, over UART, TCP, HTTP, and MQTT.

The client is not thread-safe: use one instance per device and per thread.
"""
from __future__ import annotations

import http.client
import re
import secrets
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from types import SimpleNamespace
from typing import Any, Callable, Iterator

# Two text characters read as a little-endian size are always above this value, so a "{" in log text
# is told apart from a frame as soon as the two bytes after it arrive.
MAX_PAYLOAD = 2048
IDLE_SECONDS = 0.1
MAX_LOG_BYTES = 256 * 1024
MAX_LINE_BYTES = 8 * 1024
READ_ATTEMPTS = 3

REDACTED = "<redacted>"
OMITTED_LINE = "<binary data omitted>"
SECRET_NAMES = ("password", "passwd", "token", "secret", "key", "credential", "cookie")
# Fields that can carry a secret although their name does not say so.
OPAQUE_FIELDS = {
    ("HttpClientReqSetHeader", "value"),
    ("HttpClientReqSend", "body"),
    ("MqttClientLastWill", "payload"),
    ("MqttClientReqPublish", "payload"),
    ("StorageFile", "data"),
    ("UartReq", "send_data"),
    ("UsbReq", "send_data"),
    ("UsbReq", "send_bytes"),
}
# A secret can contain spaces and delimiters, so the rest of the line goes with it.
SECRET_TEXT = re.compile(
    r"((?:pass(?:word|wd|phrase)?|pwd|psk|token|secret|key|credentials?|cookie|authorization)[\"']?\s*[:=]).*",
    re.IGNORECASE,
)
URL_USERINFO = re.compile(r"(://)[^/?#\s]*@")
URL_QUERY = re.compile(r"(://[^?\s]*\?)\S+")
BINARY_TEXT = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f\ufffd]")
# Bytes that can follow a "{" in log text.
TEXT_BYTES = frozenset(b"\t\n\r\x1b") | frozenset(range(0x20, 0x7F))


class ClientError(Exception):
    """A request that ended without a CIOT response."""

    kind = "client"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.logs = ""


class TransportError(ClientError):
    kind = "transport"


class RequestTimeout(ClientError):
    kind = "timeout"


class DeviceBusy(ClientError):
    kind = "busy"


class DecodeError(ClientError):
    kind = "decode"


def load_protocol(root: str) -> SimpleNamespace:
    """Load the generated Python protobufs, normally those in ciot_c/scripts."""
    path = Path(root).expanduser().resolve()
    if not path.exists():
        raise ValueError(f"Python protobuf root does not exist: {path}")
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    from ciot.proto.v2.iface_pb2 import DataType, GetData, IfaceInfo, IfaceType  # type: ignore[import-not-found]
    from ciot.proto.v2.msg_data_pb2 import MsgData  # type: ignore[import-not-found]
    from ciot.proto.v2.msg_pb2 import Msg, MsgType  # type: ignore[import-not-found]

    return SimpleNamespace(
        DataType=DataType,
        GetData=GetData,
        IfaceInfo=IfaceInfo,
        IfaceType=IfaceType,
        MsgData=MsgData,
        Msg=Msg,
        MsgType=MsgType,
    )


def frame(payload: bytes) -> bytes:
    return b"{" + len(payload).to_bytes(2, "little") + payload + b"}"


class FrameDecoder:
    """Split a byte stream into CIOT-S payloads and log bytes."""

    def __init__(self, accept: Callable[[bytes], bool], max_payload: int = MAX_PAYLOAD) -> None:
        self.accept = accept
        self.max_payload = max_payload
        self.log = bytearray()
        self.rejected = 0
        self._buffer = bytearray()
        self._hidden = 0
        self._suspect = 0

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer += data
        return self._scan(idle=False)

    def resync(self) -> list[bytes]:
        """Look behind an unfinished frame. Call it when the stream is idle."""
        return self._scan(idle=True)

    def _scan(self, idle: bool) -> list[bytes]:
        payloads: list[bytes] = []
        while True:
            start = self._buffer.find(b"{")
            if start < 0:
                self._discard(len(self._buffer))
                return payloads
            self._discard(start)
            state, end = self._inspect(0)
            if state == "complete":
                payloads.append(bytes(self._buffer[3 : end - 1]))
                del self._buffer[:end]
                self._hidden = max(0, self._hidden - end)
                self._suspect = 0
            elif state == "pending":
                nested = self._next_complete() if idle else -1
                if nested < 0:
                    return payloads
                self._hidden = max(self._hidden, nested)
                self._discard(nested)
            else:
                if state == "undecodable":
                    self.rejected += 1
                if state == "damaged":
                    self._suspect = self.max_payload + 4
                elif state != "text":
                    # Damaged frame: search it again, but keep its content out of the log.
                    self._hidden = max(self._hidden, end)
                self._discard(1)

    def _inspect(self, start: int) -> tuple[str, int]:
        if len(self._buffer) < start + 3:
            return "pending", 0
        size = int.from_bytes(self._buffer[start + 1 : start + 3], "little")
        if not 0 < size <= self.max_payload:
            return ("text" if TEXT_BYTES.issuperset(self._buffer[start + 1 : start + 3]) else "damaged"), 0
        end = start + size + 4
        if len(self._buffer) < end:
            return "pending", end
        if self._buffer[end - 1] != ord("}"):
            return "broken", end
        if not self.accept(bytes(self._buffer[start + 3 : end - 1])):
            return "undecodable", end
        return "complete", end

    def _next_complete(self) -> int:
        start = self._buffer.find(b"{", 1)
        while start >= 0:
            if self._inspect(start)[0] == "complete":
                return start
            start = self._buffer.find(b"{", start + 1)
        return -1

    def _discard(self, count: int) -> None:
        hidden = min(count, self._hidden)
        if hidden:
            # Marks the log line as binary, see Redactor.lines().
            self.log.append(0)
            self._hidden -= hidden
        # The end of a frame with a damaged size is unknown. Its lines are marked instead of removed,
        # so what follows can still be searched for faults.
        suspect = max(0, min(count, self._suspect) - hidden)
        self.log += self._buffer[hidden : hidden + suspect].replace(b"\n", b"\n\0")
        self.log += self._buffer[hidden + suspect : count]
        self._suspect = max(0, self._suspect - count)
        del self._buffer[:count]
        if len(self.log) > MAX_LOG_BYTES:
            del self.log[: len(self.log) - MAX_LOG_BYTES]


class Transport:
    """Carries whole protobuf payloads. `accept` tells whether a payload decodes."""

    kind = ""
    # True when send() already waited for everything the device will answer.
    request_reply = False

    def __init__(self) -> None:
        self.accept: Callable[[bytes], bool] = lambda payload: True
        self.rejected = 0

    def open(self, timeout: float) -> None:
        pass

    def close(self) -> None:
        pass

    def send(self, payload: bytes, timeout: float) -> None:
        raise NotImplementedError

    def receive(self, timeout: float) -> bytes | None:
        raise NotImplementedError

    def take_log(self) -> bytes:
        return b""


class StreamTransport(Transport):
    """CIOT-S framing over a byte stream that can also carry log text."""

    def __init__(self) -> None:
        super().__init__()
        self._decoder = FrameDecoder(lambda payload: self.accept(payload))
        self._payloads: deque[bytes] = deque()

    def _read(self, timeout: float) -> bytes:
        raise NotImplementedError

    def receive(self, timeout: float) -> bytes | None:
        if not self._payloads:
            data = self._read(min(timeout, IDLE_SECONDS))
            self._payloads.extend(self._decoder.feed(data) if data else self._decoder.resync())
            self.rejected = self._decoder.rejected
        return self._payloads.popleft() if self._payloads else None

    def take_log(self) -> bytes:
        data = bytes(self._decoder.log)
        self._decoder.log.clear()
        return data


class UartTransport(StreamTransport):
    kind = "uart"

    def __init__(self, port: str, baud: int = 115200, dtr: bool = False, rts: bool = False) -> None:
        super().__init__()
        self.port = port
        self.baud = baud
        self.dtr = dtr
        self.rts = rts
        self._serial: Any = None

    def open(self, timeout: float) -> None:
        import serial

        # The control lines are set before opening: on many boards a change afterwards is a reset.
        port = serial.Serial()
        port.port = self.port
        port.baudrate = self.baud
        port.timeout = IDLE_SECONDS
        port.write_timeout = timeout
        port.dtr = self.dtr
        port.rts = self.rts
        try:
            port.open()
        except (OSError, ValueError) as error:
            raise TransportError(f"cannot open {self.port}: {error}") from error
        self._serial = port

    def close(self) -> None:
        if self._serial is not None:
            self._serial.close()
            self._serial = None

    def send(self, payload: bytes, timeout: float) -> None:
        try:
            self._serial.write(frame(payload))
        except OSError as error:
            raise TransportError(f"write failed on {self.port}: {error}") from error

    def _read(self, timeout: float) -> bytes:
        try:
            # One byte blocks up to the port timeout, then everything available is taken.
            return self._serial.read(max(1, self._serial.in_waiting))
        except OSError as error:
            raise TransportError(f"read failed on {self.port}: {error}") from error


class TcpTransport(StreamTransport):
    """For firmware that attaches a CIOT-S decoder to its socket interface."""

    kind = "tcp"

    def __init__(self, host: str, port: int) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self._socket: socket.socket | None = None

    def open(self, timeout: float) -> None:
        try:
            self._socket = socket.create_connection((self.host, self.port), timeout=timeout)
        except OSError as error:
            raise TransportError(f"cannot connect to {self.host}:{self.port}: {error}") from error

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def send(self, payload: bytes, timeout: float) -> None:
        assert self._socket is not None
        try:
            self._socket.settimeout(timeout)
            self._socket.sendall(frame(payload))
        except OSError as error:
            raise TransportError(f"send failed: {error}") from error

    def _read(self, timeout: float) -> bytes:
        assert self._socket is not None
        try:
            self._socket.settimeout(max(timeout, 0.001))
            data = self._socket.recv(4096)
        except TimeoutError:
            return b""
        except OSError as error:
            raise TransportError(f"receive failed: {error}") from error
        if not data:
            raise TransportError("connection closed by the device")
        return data


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class HttpTransport(Transport):
    kind = "http"
    request_reply = True

    def __init__(self, url: str) -> None:
        super().__init__()
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("The device URL must use http or https")
        self.url = url
        self._payloads: deque[bytes] = deque()
        # Devices are on the local network: no proxy, and no forwarding of the request elsewhere.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def send(self, payload: bytes, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        request = urllib.request.Request(
            self.url, data=payload, method="POST", headers={"Content-Type": "application/octet-stream"}
        )
        while True:
            try:
                with self._opener.open(request, timeout=max(deadline - time.monotonic(), 0.001)) as response:
                    body = response.read(MAX_PAYLOAD + 1)
                break
            except urllib.error.HTTPError as error:
                error.close()
                if error.code == 408:
                    raise RequestTimeout("the device did not answer in time (HTTP 408)") from error
                if error.code != 503:
                    raise TransportError(f"HTTP {error.code}") from error
                # The Core did not take the message, so sending it again cannot run it twice.
                delay = _retry_after(error.headers.get("Retry-After"))
                if time.monotonic() + delay >= deadline:
                    raise DeviceBusy("the device is busy (HTTP 503)") from error
                time.sleep(delay)
            except TimeoutError as error:
                raise RequestTimeout("no HTTP response") from error
            except (OSError, http.client.HTTPException) as error:
                reason = getattr(error, "reason", error)
                if isinstance(reason, TimeoutError):
                    raise RequestTimeout("no HTTP connection") from error
                raise TransportError(f"HTTP request failed: {reason}") from error
        if len(body) > MAX_PAYLOAD:
            raise DecodeError(f"the HTTP response is larger than {MAX_PAYLOAD} bytes")
        if self.accept(body):
            self._payloads.append(body)
        else:
            self.rejected += 1

    def receive(self, timeout: float) -> bytes | None:
        return self._payloads.popleft() if self._payloads else None


def _retry_after(value: str | None) -> float:
    try:
        return max(0.1, float(value or 1))
    except ValueError:
        return 1.0


class MqttTransport(Transport):
    """Topics are named from the device side, as in its MQTT client configuration."""

    kind = "mqtt"

    def __init__(
        self,
        host: str,
        device_pub: str,
        device_sub: str,
        port: int = 1883,
        username: str | None = None,
        password: str | None = None,
        tls: bool = False,
        qos: int = 0,
    ) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self.device_pub = device_pub
        self.device_sub = device_sub
        self.qos = qos
        self._username = username
        self._password = password
        self._tls = tls
        self._client: Any = None
        self._payloads: SimpleQueue[bytes] = SimpleQueue()
        self._state: SimpleQueue[str] = SimpleQueue()

    def open(self, timeout: float) -> None:
        import paho.mqtt.client as mqtt

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"ciot-host-{secrets.token_hex(6)}")
        if self._username is not None:
            client.username_pw_set(self._username, self._password)
        if self._tls:
            client.tls_set()
        client.connect_timeout = timeout
        client.on_connect = self._on_connect
        client.on_subscribe = self._on_subscribe
        client.on_message = self._on_message
        self._client = client
        try:
            client.connect(self.host, self.port)
        except (OSError, ValueError) as error:
            self._client = None
            raise TransportError(f"cannot connect to broker {self.host}:{self.port}: {error}") from error
        client.loop_start()
        try:
            state = self._state.get(timeout=timeout)
        except Empty:
            state = "no answer from the broker"
        if state:
            self.close()
            raise TransportError(f"broker {self.host}:{self.port}: {state}")

    def close(self) -> None:
        if self._client is not None:
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None

    def send(self, payload: bytes, timeout: float) -> None:
        if not self._client.is_connected():
            raise TransportError("not connected to the broker")
        result = self._client.publish(self.device_sub, payload, qos=self.qos)
        if result.rc != 0:
            raise TransportError(f"publish failed with code {result.rc}")

    def receive(self, timeout: float) -> bytes | None:
        try:
            payload = self._payloads.get(timeout=min(timeout, IDLE_SECONDS))
        except Empty:
            if not self._client.is_connected():
                raise TransportError("connection to the broker was lost") from None
            return None
        if self.accept(payload):
            return payload
        self.rejected += 1
        return None

    def _on_connect(self, client: Any, userdata: Any, flags: Any, reason: Any, properties: Any) -> None:
        if reason.is_failure:
            self._state.put(f"connection refused: {reason}")
        else:
            client.subscribe(self.device_pub, qos=self.qos)

    def _on_subscribe(self, client: Any, userdata: Any, mid: int, reasons: Any, properties: Any) -> None:
        self._state.put("subscription refused" if any(reason.is_failure for reason in reasons) else "")

    def _on_message(self, client: Any, userdata: Any, message: Any) -> None:
        # A retained message was published before this session.
        if not message.retain:
            self._payloads.put(message.payload)


def redact(name: str, value: Any) -> Any:
    """Redact plain data by key name. Use Redactor for protobuf messages."""
    if isinstance(value, dict):
        return {key: redact(key, item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(name, item) for item in value]
    if _secret_name(name):
        return REDACTED
    return redact_text(value) if isinstance(value, str) else value


def redact_text(text: str) -> str:
    text = URL_USERINFO.sub(rf"\g<1>{REDACTED}@", text)
    text = URL_QUERY.sub(rf"\g<1>{REDACTED}", text)
    return SECRET_TEXT.sub(rf"\g<1>{REDACTED}", text)


def _secret_name(name: str) -> bool:
    return any(secret in name.lower() for secret in SECRET_NAMES)


def _secret_field(descriptor: Any, name: str) -> bool:
    return _secret_name(name) or (descriptor.name, name) in OPAQUE_FIELDS


class Redactor:
    """Removes secrets from output, including the ones seen in earlier messages."""

    def __init__(self) -> None:
        self._known: set[str] = set()
        self._after_binary = False

    def learn(self, message: Any) -> None:
        for value in _secret_values(message):
            self.learn_value(value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value)

    def learn_value(self, value: str) -> None:
        # Logs are redacted line by line, so each line of the value is a secret too.
        self._known.update(part for part in (value, *value.splitlines()) if part.strip())

    def text(self, text: str) -> str:
        for value in sorted(self._known, key=len, reverse=True):
            if len(value) >= 4:
                text = text.replace(value, REDACTED)
            else:
                # Inside a longer word, a short value is unrelated text.
                text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", REDACTED, text)
        return redact_text(text)

    def lines(self, data: bytes) -> str:
        output: list[str] = []
        for line in data.decode("utf-8", errors="replace").splitlines(keepends=True):
            binary = BINARY_TEXT.search(line) is not None
            # A newline can be part of the binary data, so the line after it is not trusted either.
            if binary or self._after_binary:
                if not output or output[-1] != OMITTED_LINE + "\n":
                    output.append(OMITTED_LINE + "\n")
            else:
                output.append(self.text(line))
            self._after_binary = binary
        return "".join(output)

    def message(self, message: Any) -> dict[str, Any]:
        from google.protobuf.json_format import MessageToDict

        return self._fields(message.DESCRIPTOR, MessageToDict(message, preserving_proto_field_name=True))

    def _fields(self, descriptor: Any, values: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for name, value in values.items():
            nested = descriptor.fields_by_name[name].message_type
            if _secret_field(descriptor, name):
                result[name] = REDACTED
            elif nested is not None:
                result[name] = (
                    [self._fields(nested, item) for item in value]
                    if isinstance(value, list)
                    else self._fields(nested, value)
                )
            else:
                result[name] = self.text(value) if isinstance(value, str) else value
        return result


def _secret_values(message: Any) -> Iterator[Any]:
    for field, value in message.ListFields():
        if _secret_field(message.DESCRIPTOR, field.name):
            yield value
        elif field.message_type is not None:
            for item in [value] if hasattr(value, "ListFields") else value:
                yield from _secret_values(item)


@dataclass
class Response:
    """A CIOT answer. `error` is a CIOT error code, 0 when the device accepted the request."""

    message: Any
    error: int
    error_name: str
    logs: str

    @property
    def ok(self) -> bool:
        return self.error == 0


class CiotClient:
    """Send requests and match their responses.

    Other messages are kept in `events`, without a limit: a caller that runs for long must take them out.
    """

    def __init__(self, transport: Transport, protocol: SimpleNamespace, timeout: float = 3.0) -> None:
        self.transport = transport
        self.protocol = protocol
        self.timeout = timeout
        self.redactor = Redactor()
        self.events: deque[Any] = deque()
        self._log = b""
        # A random start keeps late responses to an earlier session from matching.
        self._next_id = secrets.randbelow(2**31) + 1
        transport.accept = self._decodes

    def __enter__(self) -> CiotClient:
        self.transport.open(self.timeout)
        return self

    def __exit__(self, *_: Any) -> None:
        self.transport.close()

    def get_data(self, iface_id: int, iface_type: int, data_type: int, timeout: float | None = None) -> Response:
        data = self.protocol.MsgData(get_data=self.protocol.GetData(type=data_type))
        return self.request(iface_id, iface_type, data, timeout)

    def request(self, iface_id: int, iface_type: int, data: Any, timeout: float | None = None) -> Response:
        request = self.protocol.Msg(
            id=self._next_id,
            iface=self.protocol.IfaceInfo(id=iface_id, type=iface_type),
            data=data,
        )
        self._next_id = self._next_id % (2**32 - 1) + 1
        self.redactor.learn(request)
        try:
            message = self._exchange(request, self.timeout if timeout is None else timeout)
        except ClientError as error:
            error.logs = self.take_logs()
            raise
        code = int(message.error)
        known = message.DESCRIPTOR.fields_by_name["error"].enum_type.values_by_number
        name = known[code].name if code in known else f"ERR_UNKNOWN_{code}"
        return Response(message, code, name, self.take_logs())

    def poll(self, timeout: float) -> None:
        """Collect events without sending a request."""
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            message = self._receive(remaining)
            if message is not None:
                self.events.append(message)
            elif self.transport.request_reply:
                return

    def take_logs(self) -> str:
        """Return the redacted log. An unfinished line waits, since it can end inside a secret."""
        data = self._log + self.transport.take_log()
        end = data.rfind(b"\n") + 1
        self._log = data[end:]
        if len(self._log) > MAX_LINE_BYTES:
            # Showing a part of the line could show a part of a secret, so all of it is marked as binary.
            self._log = b"\0"
        return self.redactor.lines(data[:end])

    def _exchange(self, request: Any, timeout: float) -> Any:
        deadline = time.monotonic() + timeout
        rejected = self.transport.rejected
        payload = request.SerializeToString()
        # A server that answers with an older response still owes the current one. Asking again is
        # safe only for reads.
        reads = request.data.WhichOneof("type") == "get_data"
        attempts = READ_ATTEMPTS if self.transport.request_reply and reads else 1
        for _ in range(attempts):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.transport.send(payload, remaining)
            while (remaining := deadline - time.monotonic()) > 0:
                message = self._receive(remaining)
                if message is None:
                    if self.transport.request_reply:
                        break
                elif self._answers(request, message):
                    return message
                else:
                    self.events.append(message)
        if self.transport.rejected > rejected:
            raise DecodeError("the device sent data that is not a CIOT message")
        raise RequestTimeout("no response matched the request")

    def _receive(self, timeout: float) -> Any:
        payload = self.transport.receive(timeout)
        if payload is None:
            return None
        message = self.protocol.Msg.FromString(payload)
        self.redactor.learn(message)
        return message

    def _answers(self, request: Any, message: Any) -> bool:
        if message.type != self.protocol.MsgType.MSG_TYPE_RESPONSE or message.id != request.id:
            return False
        if message.iface == request.iface:
            return True
        # The Core answers as itself, or with the type cleared, when it refuses a request.
        types = self.protocol.IfaceType
        refusals = ((0, types.IFACE_TYPE_CIOT), (request.iface.id, types.IFACE_TYPE_UNDEFINED))
        return message.error != 0 and (message.iface.id, message.iface.type) in refusals

    def _decodes(self, payload: bytes) -> bool:
        from google.protobuf.message import DecodeError as ProtobufDecodeError

        try:
            self.protocol.Msg.FromString(payload)
        except ProtobufDecodeError:
            return False
        return bool(payload)
