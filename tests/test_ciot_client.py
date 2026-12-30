import contextlib
import io
import json
import os
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ciot_client  # noqa: E402
import ciot_map  # noqa: E402
from ciot_client import (  # noqa: E402
    CiotClient,
    DecodeError,
    DeviceBusy,
    FrameDecoder,
    HttpTransport,
    MqttTransport,
    Redactor,
    RequestTimeout,
    StreamTransport,
    TcpTransport,
    TransportError,
    UartTransport,
    frame,
    redact_text,
)

PROTOS_ROOT = os.environ.get("CIOT_PYTHON_PROTOS_ROOT") or str(ROOT.parent / "ciot_c" / "scripts")
PROTOCOL = ciot_client.load_protocol(PROTOS_ROOT)
Msg = PROTOCOL.Msg
MsgData = PROTOCOL.MsgData
MsgType = PROTOCOL.MsgType
IfaceInfo = PROTOCOL.IfaceInfo
IfaceType = PROTOCOL.IfaceType
DataType = PROTOCOL.DataType
SYS = IfaceType.IFACE_TYPE_SYS
MQTT = IfaceType.IFACE_TYPE_MQTT_CLIENT
WIFI = IfaceType.IFACE_TYPE_WIFI


def reply(request, **changes):
    message = Msg(id=request.id, iface=request.iface, type=MsgType.MSG_TYPE_RESPONSE)
    message.data.sys.info.hw_name = "bench"
    for name, value in changes.items():
        if name == "iface":
            message.iface.CopyFrom(value)
        else:
            setattr(message, name, value)
    return message


def packed(message):
    return frame(message.SerializeToString())


class ScriptedStream(StreamTransport):
    """Answers each request with the byte chunks returned by `script`."""

    def __init__(self, script):
        super().__init__()
        self.script = script
        self.chunks = []
        self.requests = []

    def send(self, payload, timeout):
        request = Msg.FromString(payload)
        self.requests.append(request)
        self.chunks += self.script(request)

    def _read(self, timeout):
        return self.chunks.pop(0) if self.chunks else b""


def ask(script, timeout=0.2, iface=(4, SYS), data=None):
    client = CiotClient(ScriptedStream(script), PROTOCOL, timeout)
    if data is None:
        return client, client.get_data(*iface, DataType.DATA_TYPE_INFO)
    return client, client.request(*iface, data)


class FrameDecoderTests(unittest.TestCase):
    def decoder(self):
        return FrameDecoder(lambda payload: payload.startswith(b"ok"))

    def test_frame_split_in_single_bytes(self) -> None:
        decoder = self.decoder()
        found = [item for byte in frame(b"ok}{1") for item in decoder.feed(bytes([byte]))]
        self.assertEqual(found, [b"ok}{1"])

    def test_brace_in_log_text_is_kept_as_log(self) -> None:
        decoder = self.decoder()
        self.assertEqual(decoder.feed(b"cfg {a: {1}} end\n" + frame(b"ok") + b"tail\n"), [b"ok"])
        self.assertEqual(bytes(decoder.log), b"cfg {a: {1}} end\ntail\n")

    def test_wrong_terminator_and_undecodable_payload_do_not_lose_the_next_frame(self) -> None:
        decoder = self.decoder()
        self.assertEqual(decoder.feed(b"{\x02\x00abX" + frame(b"no") + frame(b"ok")), [b"ok"])
        self.assertEqual(decoder.rejected, 1)

    def test_lines_after_a_damaged_size_are_marked_until_the_next_frame(self) -> None:
        decoder = self.decoder()
        self.assertEqual(decoder.feed(b"boot\n{\xff\xffone\ntwo\nthree\n" + frame(b"ok") + b"ready\n"), [b"ok"])
        self.assertIn(b"three", decoder.log)
        text = Redactor().lines(bytes(decoder.log) + b"next\nlater\n")
        self.assertEqual(text, f"boot\n{ciot_client.OMITTED_LINE}\nlater\n")

    def test_unfinished_frame_is_abandoned_only_when_idle(self) -> None:
        decoder = self.decoder()
        self.assertEqual(decoder.feed(b"{\x00\x04cut" + frame(b"ok")), [])
        self.assertEqual(decoder.resync(), [b"ok"])

    def test_slow_frame_survives_an_idle_period(self) -> None:
        decoder = self.decoder()
        data = frame(b"ok-slow")
        self.assertEqual(decoder.feed(data[:5]), [])
        self.assertEqual(decoder.resync(), [])
        self.assertEqual(decoder.feed(data[5:]), [b"ok-slow"])


class CorrelationTests(unittest.TestCase):
    def test_unrelated_messages_are_kept_as_events(self) -> None:
        def script(request):
            return [
                b"I (10) boot {x}\n"
                + packed(reply(request, id=request.id - 1))
                + packed(reply(request, type=MsgType.MSG_TYPE_NOTIFICATION))
                + packed(reply(request, iface=IfaceInfo(id=9, type=SYS)))
                + packed(reply(request)),
            ]

        client, response = ask(script)
        self.assertTrue(response.ok)
        self.assertEqual(response.message.data.sys.info.hw_name, "bench")
        self.assertEqual(len(client.events), 3)
        self.assertEqual(response.logs, "I (10) boot {x}\n")

    def test_request_echo_is_not_a_response(self) -> None:
        with self.assertRaises(RequestTimeout):
            ask(lambda request: [packed(request)])

    def test_ciot_error_is_a_response(self) -> None:
        _, response = ask(lambda request: [packed(reply(request, error=7))])
        self.assertFalse(response.ok)
        self.assertEqual(response.error_name, "ERR_BUSY")

    def test_core_can_refuse_a_request_as_itself(self) -> None:
        for sender in (
            IfaceInfo(id=4, type=IfaceType.IFACE_TYPE_UNDEFINED),
            IfaceInfo(id=0, type=IfaceType.IFACE_TYPE_CIOT),
        ):
            with self.subTest(sender=sender.type):
                _, response = ask(lambda request: [packed(reply(request, error=1, iface=sender))])
                self.assertFalse(response.ok)
                with self.assertRaises(RequestTimeout):
                    ask(lambda request: [packed(reply(request, iface=sender))])

    def test_refusal_for_another_interface_is_not_a_response(self) -> None:
        for sender in (
            IfaceInfo(id=9, type=IfaceType.IFACE_TYPE_UNDEFINED),
            IfaceInfo(id=9, type=IfaceType.IFACE_TYPE_CIOT),
        ):
            with self.subTest(sender=sender.type):
                _, response = ask(
                    lambda request: [packed(reply(request, error=1, iface=sender)) + packed(reply(request))]
                )
                self.assertTrue(response.ok)

    def test_unknown_error_code_is_reported(self) -> None:
        _, response = ask(lambda request: [packed(reply(request, error=9999))])
        self.assertEqual(response.error_name, "ERR_UNKNOWN_9999")

    def test_timeout_and_decode_errors_are_separate(self) -> None:
        with self.assertRaises(RequestTimeout) as caught:
            ask(lambda request: [b"still booting\n"])
        self.assertEqual(caught.exception.logs, "still booting\n")
        with self.assertRaises(DecodeError):
            ask(lambda request: [frame(b"\xff\xff\xff")])

    def test_stream_request_is_sent_once(self) -> None:
        transport = ScriptedStream(lambda request: [packed(reply(request, id=request.id - 1))])
        with self.assertRaises(RequestTimeout):
            CiotClient(transport, PROTOCOL, 0.2).get_data(4, SYS, DataType.DATA_TYPE_INFO)
        self.assertEqual(len(transport.requests), 1)


class RedactionTests(unittest.TestCase):
    def test_log_text(self) -> None:
        self.assertNotIn("p]a ss", redact_text("Starting Station [ssid:lab pass:p]a ss]"))
        self.assertEqual(redact_text("mqtt://user:pw@host:1883"), "mqtt://<redacted>@host:1883")
        self.assertNotIn("abc", redact_text("GET https://host/fw.bin?sig=abc"))
        self.assertEqual(redact_text("I (12) wifi: state: connected"), "I (12) wifi: state: connected")

    def test_message_fields_that_hide_a_secret(self) -> None:
        redactor = Redactor()
        message = Msg()
        message.data.mqtt_client.config.url = "mqtt://u:hunter22@broker"
        message.data.mqtt_client.config.password = "hunter22"
        message.data.mqtt_client.config.topics.pub = "device/pub"
        text = json.dumps(redactor.message(message))
        self.assertNotIn("hunter22", text)
        self.assertIn("device/pub", text)

        header = Msg()
        header.data.http_client.request.set_header.header = "Authorization"
        header.data.http_client.request.set_header.value = "Bearer hunter22"
        self.assertNotIn("hunter22", json.dumps(redactor.message(header)))

    def test_every_opaque_field_exists_in_the_protocol(self) -> None:
        found = set()
        pending = [Msg.DESCRIPTOR]
        visited = set()
        while pending:
            descriptor = pending.pop()
            if descriptor.full_name in visited:
                continue
            visited.add(descriptor.full_name)
            for field in descriptor.fields:
                found.add((descriptor.name, field.name))
                if field.message_type is not None:
                    pending.append(field.message_type)
        self.assertEqual(ciot_client.OPAQUE_FIELDS - found, set())

    def test_password_from_a_frame_is_removed_from_later_logs(self) -> None:
        data = MsgData()
        data.wifi.config.password = "correct horse"

        def script(request):
            return [packed(reply(request)), b"joining with correct horse now\n"]

        client, response = ask(script, iface=(3, WIFI), data=data)
        client.poll(0.05)
        self.assertEqual(client.take_logs(), "joining with <redacted> now\n")
        self.assertNotIn("correct", response.logs)

    def test_short_and_multiline_secrets_are_removed(self) -> None:
        redactor = Redactor()
        redactor.learn_value("abc")
        redactor.learn_value("alpha\nbeta")
        self.assertEqual(redactor.lines(b"[abc] abcd\n"), "[<redacted>] abcd\n")
        self.assertEqual(redactor.lines(b"alpha\nbeta\n"), "<redacted>\n<redacted>\n")

    def test_unfinished_log_line_waits_for_its_end(self) -> None:
        client, response = ask(lambda request: [b"pass:hun" + packed(reply(request)), b"ter22\nready\n"])
        self.assertEqual(response.logs, "")
        client.poll(0.05)
        self.assertEqual(client.take_logs(), "pass:<redacted>\nready\n")

    def test_line_without_an_end_does_not_grow_and_is_left_out(self) -> None:
        client = ciot_client.CiotClient(ciot_client.Transport(), PROTOCOL)
        chunks = [b"first\n" + b"x" * 9000, b"token: ab", b"c123\nnext\nlast\n"]
        client.transport.take_log = lambda: chunks.pop(0)
        self.assertEqual(client.take_logs(), "first\n")
        self.assertEqual(client.take_logs(), "")
        self.assertLess(len(client._log), 100)
        self.assertEqual(client.take_logs(), ciot_client.OMITTED_LINE + "\nlast\n")

    def test_damaged_frame_content_does_not_reach_the_logs(self) -> None:
        def script(request):
            message = reply(request, iface=IfaceInfo(id=3, type=WIFI))
            message.data.wifi.config.password = "hunter22\nhunter33"
            broken = packed(message)[:-1] + b"X"
            return [b"before\n" + broken + b"\nafter\nlast\n" + packed(reply(request))]

        _, response = ask(script)
        self.assertNotIn("hunter", response.logs)
        self.assertIn("before\n", response.logs)
        self.assertIn("last\n", response.logs)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        request = Msg.FromString(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        status, body, headers = self.server.script(request, len(self.server.requests))
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def http_client(script, timeout=2.0):
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.script = script
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        transport = HttpTransport(f"http://127.0.0.1:{server.server_port}/v1/device")
        with CiotClient(transport, PROTOCOL, timeout) as client:
            yield client, server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class HttpTests(unittest.TestCase):
    def info(self, client):
        return client.get_data(4, SYS, DataType.DATA_TYPE_INFO)

    def test_request_and_response(self) -> None:
        with http_client(lambda request, count: (200, reply(request).SerializeToString(), {})) as (client, _):
            self.assertTrue(self.info(client).ok)

    def test_read_is_repeated_after_a_stale_response(self) -> None:
        def script(request, count):
            message = reply(request, id=request.id - 1) if count == 1 else reply(request)
            return 200, message.SerializeToString(), {}

        with http_client(script) as (client, server):
            self.assertTrue(self.info(client).ok)
            self.assertEqual(len(server.requests), 2)
            self.assertEqual(len(client.events), 1)

    def test_write_is_not_repeated_after_a_stale_response(self) -> None:
        data = MsgData()
        data.wifi.config.ssid = "lab"
        script = lambda request, count: (200, reply(request, id=request.id - 1).SerializeToString(), {})
        with http_client(script) as (client, server):
            with self.assertRaises(RequestTimeout):
                client.request(3, WIFI, data)
            self.assertEqual(len(server.requests), 1)

    def test_busy_device_is_retried_until_the_deadline(self) -> None:
        def recovers(request, count):
            if count == 1:
                return 503, b"", {"Retry-After": "0"}
            return 200, reply(request).SerializeToString(), {}

        with http_client(recovers) as (client, _):
            self.assertTrue(self.info(client).ok)
        with http_client(lambda request, count: (503, b"", {"Retry-After": "1"}), 0.3) as (client, _):
            with self.assertRaises(DeviceBusy):
                self.info(client)

    def test_oversized_response_is_rejected(self) -> None:
        def script(request, count):
            message = reply(request)
            return 200, message.SerializeToString().ljust(ciot_client.MAX_PAYLOAD + 1, b"\0"), {}

        with http_client(script) as (client, _):
            with self.assertRaisesRegex(DecodeError, "larger"):
                self.info(client)

    def test_connection_timeout_is_a_timeout(self) -> None:
        client = CiotClient(HttpTransport("http://127.0.0.1:1/"), PROTOCOL)
        with mock.patch("socket.create_connection", side_effect=TimeoutError("timed out")):
            with self.assertRaises(RequestTimeout):
                self.info(client)

    def test_status_codes_map_to_errors(self) -> None:
        for status, headers, expected in (
            (408, {}, RequestTimeout),
            (500, {}, TransportError),
            (400, {}, TransportError),
            (302, {"Location": "http://127.0.0.1:9/"}, TransportError),
        ):
            with self.subTest(status=status), http_client(lambda *_: (status, b"", headers)) as (client, _):
                with self.assertRaises(expected):
                    self.info(client)
        with http_client(lambda *_: (200, b"<html>", {})) as (client, _):
            with self.assertRaises(DecodeError):
                self.info(client)

    def test_unreachable_device_and_invalid_scheme(self) -> None:
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with CiotClient(HttpTransport(f"http://127.0.0.1:{port}/"), PROTOCOL, 5.0) as client:
            with self.assertRaises(TransportError):
                self.info(client)
        with self.assertRaises(ValueError):
            HttpTransport("file:///etc/passwd")


@contextlib.contextmanager
def tcp_server(serve):
    listener = socket.create_server(("127.0.0.1", 0))

    def run():
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            serve(connection)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        thread.join()
        listener.close()


class TcpTests(unittest.TestCase):
    def test_request_and_response(self) -> None:
        def serve(connection):
            request = Msg.FromString(connection.recv(4096)[3:-1])
            data = b"log\n" + packed(reply(request))
            connection.sendall(data[:9])
            connection.sendall(data[9:])

        with tcp_server(serve) as port, CiotClient(TcpTransport("127.0.0.1", port), PROTOCOL) as client:
            response = client.get_data(4, SYS, DataType.DATA_TYPE_INFO)
        self.assertTrue(response.ok)
        self.assertEqual(response.logs, "log\n")

    def test_closed_connection_is_a_transport_error(self) -> None:
        with tcp_server(lambda connection: connection.recv(4096)) as port:
            with CiotClient(TcpTransport("127.0.0.1", port), PROTOCOL) as client:
                with self.assertRaises(TransportError):
                    client.get_data(4, SYS, DataType.DATA_TYPE_INFO)


def read_packet(stream):
    head = stream.read(1)
    if not head:
        return 0, b""
    size = shift = 0
    while True:
        byte = stream.read(1)[0]
        size |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return head[0], stream.read(size)


def publish_packet(topic, payload, retain=False):
    body = len(topic).to_bytes(2, "big") + topic.encode() + payload
    size = len(body)
    encoded = bytearray()
    while True:
        size, byte = divmod(size, 128)
        encoded.append(byte | (0x80 if size else 0))
        if not size:
            return bytes([0x30 | retain]) + bytes(encoded) + body


def mqtt_device(connack=0, suback=0, topics=None):
    """A broker with one device behind it, limited to what one client session needs."""

    def serve(connection):
        with connection.makefile("rb") as stream:
            while True:
                head, body = read_packet(stream)
                kind = head & 0xF0
                if kind == 0x10:
                    connection.sendall(bytes([0x20, 2, 0, connack]))
                elif kind == 0x80:
                    connection.sendall(bytes([0x90, 3]) + body[:2] + bytes([suback]))
                elif kind == 0x30:
                    size = int.from_bytes(body[:2], "big")
                    if topics is not None:
                        topics.append(body[2 : 2 + size].decode())
                    request = Msg.FromString(body[2 + size :])
                    connection.sendall(
                        publish_packet("dev/pub", reply(request, error=1).SerializeToString(), retain=True)
                        + publish_packet("dev/pub", reply(request, id=request.id - 1).SerializeToString())
                        + publish_packet("dev/pub", reply(request).SerializeToString())
                    )
                else:
                    return

    return serve


class MqttTests(unittest.TestCase):
    def client(self, port, timeout=5.0):
        return CiotClient(MqttTransport("127.0.0.1", "dev/pub", "dev/sub", port=port), PROTOCOL, timeout)

    def test_request_goes_to_the_topic_the_device_subscribes_to(self) -> None:
        topics = []
        with tcp_server(mqtt_device(topics=topics)) as port, self.client(port) as client:
            response = client.get_data(4, SYS, DataType.DATA_TYPE_INFO)
        self.assertTrue(response.ok)
        self.assertEqual(topics, ["dev/sub"])
        self.assertEqual(len(client.events), 1)

    def test_refused_connection_and_subscription(self) -> None:
        for options in ({"connack": 5}, {"suback": 0x80}):
            with self.subTest(**options), tcp_server(mqtt_device(**options)) as port:
                with self.assertRaises(TransportError):
                    with self.client(port):
                        pass


class FakeSerial:
    """Stands in for serial.Serial with a CIOT device on the other side."""

    lines_at_open = None

    def __init__(self):
        self.pending = bytearray()

    def open(self):
        FakeSerial.lines_at_open = (self.dtr, self.rts)

    def close(self):
        pass

    @property
    def in_waiting(self):
        return len(self.pending)

    def read(self, size):
        data = bytes(self.pending[:size])
        del self.pending[:size]
        return data

    def write(self, data):
        request = Msg.FromString(data[3:-1])
        answer = reply(request)
        read = request.data.get_data.type
        if request.iface.id == 0:
            answer.data.ciot.info.ifaces.extend([IfaceType.IFACE_TYPE_CIOT, IfaceType.IFACE_TYPE_UNDEFINED, MQTT])
        elif read == DataType.DATA_TYPE_CONFIG:
            answer.data.mqtt_client.config.password = "hunter22"
        elif read == DataType.DATA_TYPE_INFO:
            answer.error = 1
        else:
            self.pending += b"no answer {yet}\n"
            return
        self.pending += b"connecting pass:hunter22\n" + packed(reply(request, id=request.id - 1)) + packed(answer)


class UartTests(unittest.TestCase):
    def test_mapper_keeps_its_output_structure(self) -> None:
        argv = ["ciot_map.py", "--port", "TEST", "--python-protos-root", PROTOS_ROOT, "--timeout", "0.2"]
        output = io.StringIO()
        with mock.patch("serial.Serial", FakeSerial), mock.patch.object(sys, "argv", argv):
            with contextlib.redirect_stdout(output):
                self.assertEqual(ciot_map.main(), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(FakeSerial.lines_at_open, (False, False))
        self.assertNotIn("hunter22", output.getvalue())
        self.assertEqual(set(result), {"transport", "core", "interfaces"})
        self.assertEqual(result["transport"], {"kind": "uart", "port": "TEST", "baud": 115200})
        self.assertEqual([item["id"] for item in result["interfaces"]], [0, 1, 2])
        self.assertTrue(result["interfaces"][1]["config"]["skipped"])
        mqtt = result["interfaces"][2]
        self.assertEqual(mqtt["type_name"], "IFACE_TYPE_MQTT_CLIENT")
        self.assertEqual(set(mqtt["config"]), {"supported", "error", "response", "logs"})
        self.assertTrue(mqtt["config"]["supported"])
        self.assertFalse(mqtt["info"]["supported"])
        self.assertEqual(mqtt["status"], {"supported": False, "error": "timeout", "logs": "no answer {yet}\n"})

    def test_missing_port_is_a_transport_error(self) -> None:
        with self.assertRaises(TransportError):
            UartTransport("ciot-port-that-does-not-exist").open(1.0)


if __name__ == "__main__":
    unittest.main()
