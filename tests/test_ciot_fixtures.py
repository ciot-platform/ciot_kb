import contextlib
import hashlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from queue import Empty, Queue
from unittest import mock

import paho.mqtt.client as mqtt

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import ciot_fixtures as fixtures  # noqa: E402
import ciot_lab  # noqa: E402
from ciot_build import WIFI_SETTINGS  # noqa: E402

PASSWORD = "broker-pass-123"


class FixtureCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patcher = mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(self.root / "state.json")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.stop_all)

    def stop_all(self) -> None:
        for item in fixtures.status(None):
            fixtures.stop(item["id"], item["owner"])

    def lab(self, *arguments: str) -> tuple[int, dict]:
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["ciot_lab.py", "fixture", *arguments]):
            with contextlib.redirect_stdout(output):
                code = ciot_lab.main()
        return code, json.loads(output.getvalue())

    def start(self, kind: str, *arguments: str) -> dict:
        code, result = self.lab("start", kind, "--owner", "me", *arguments)
        self.assertEqual(code, 0, result)
        return result["fixtures"][0]

    def events(self, item: dict) -> list[dict]:
        return [json.loads(line) for line in Path(item["events_file"]).read_text(encoding="utf-8").splitlines()]


class LifecycleTests(FixtureCase):
    def test_start_status_and_stop(self) -> None:
        item = self.start("http")
        self.assertEqual((item["bind"], item["health"]), ("127.0.0.1", "ok"))
        self.assertNotIn("token", item)
        code, result = self.lab("status")
        self.assertEqual((code, [entry["id"] for entry in result["fixtures"]]), (0, [item["id"]]))
        code, result = self.lab("stop", "--id", item["id"], "--owner", "me")
        self.assertEqual((code, result["fixtures"][0]["was_running"]), (0, True))
        self.assertFalse(fixtures.reachable("127.0.0.1", item["port"]))
        self.assertEqual(self.lab("status")[1]["fixtures"], [])

    def test_interrupted_start_leaves_no_process(self) -> None:
        started = []
        popen = subprocess.Popen

        def record(*args, **options):
            started.append(popen(*args, **options))
            return started[-1]

        with mock.patch.object(fixtures.subprocess, "Popen", record), mock.patch.object(
            fixtures.time, "sleep", side_effect=KeyboardInterrupt
        ), self.assertRaises(KeyboardInterrupt):
            fixtures.start("http", "me", "127.0.0.1", 0, 30, [])
        self.assertIsNotNone(started[0].returncode)
        self.assertEqual(list(fixtures.fixtures_path().iterdir()), [])

    def test_other_sessions_cannot_change_or_stop_it(self) -> None:
        item = self.start("http")
        for arguments in (("stop",), ("set", "--pause")):
            code, result = self.lab(*arguments, "--id", item["id"], "--owner", "other")
            self.assertEqual((code, result["result"]), (5, "blocked"))
        self.assertEqual(fixtures.status(item["id"])[0]["health"], "ok")

    def test_control_needs_the_token(self) -> None:
        item = self.start("http")
        record = fixtures.read_record(item["id"])
        self.assertIsNone(fixtures.control({**record, "token": "wrong"}, {"stop": True}))
        self.assertEqual(fixtures.status(item["id"])[0]["health"], "ok")

    def test_lost_fixture_is_reported_and_forgotten(self) -> None:
        item = self.start("http")
        path = fixtures.fixtures_path() / item["id"] / "fixture.json"
        record = path.read_text(encoding="utf-8")
        fixtures.stop(item["id"], "me")
        path.write_text(record, encoding="utf-8")
        code, result = self.lab("status")
        self.assertEqual((code, result["fixtures"][0]["health"]), (6, "lost"))
        self.assertFalse(fixtures.stop(item["id"], "me")["was_running"])
        self.assertFalse(path.exists())

    def test_it_ends_by_itself(self) -> None:
        self.start("http", "--seconds", "1")
        deadline = time.monotonic() + 10
        while fixtures.status(None) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(fixtures.status(None), [])

    def test_used_port_and_open_bind_are_refused(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            code, result = self.lab("start", "http", "--owner", "me", "--port", str(server.getsockname()[1]))
        self.assertEqual(code, 5)
        self.assertIn("cannot listen", result["reasons"][0])
        self.assertEqual(self.lab("start", "http", "--owner", "me", "--bind", "0.0.0.0")[0], 5)
        self.assertEqual(list(fixtures.fixtures_path().iterdir()), [])

    def test_invalid_arguments_give_a_blocked_result(self) -> None:
        for arguments in (
            ("start", "http", "--owner", "me", "--bind", "nowhere"),
            ("start", "http", "--owner", "not valid!"),
            ("set", "--id", "http-1", "--owner", "me"),
        ):
            with self.subTest(arguments):
                code, result = self.lab(*arguments)
                self.assertEqual((code, result["result"]), (5, "blocked"))

    def test_wifi_credentials_come_from_the_untracked_file(self) -> None:
        self.assertIsNone(fixtures.wifi_credentials(self.root))
        path = self.root / WIFI_SETTINGS
        path.parent.mkdir(parents=True)
        path.write_text(
            '#define EXAMPLE_WIFI_STA_SSID "lab"\n#define EXAMPLE_WIFI_STA_PASSWORD "secret 1"\n', encoding="utf-8"
        )
        self.assertEqual(fixtures.wifi_credentials(self.root), ("lab", "secret 1"))


class HttpTests(FixtureCase):
    def request(self, item: dict, method: str = "POST", path: str = "/api", body: bytes = b"hello") -> tuple[int, bytes]:
        connection = http.client.HTTPConnection(item["bind"], item["port"], timeout=10)
        try:
            connection.request(method, path, body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def test_faults(self) -> None:
        item = self.start("http")
        self.assertEqual(self.request(item), (200, b"hello"))

        def fault(*faults: str) -> None:
            arguments = [part for name in faults for part in ("--fault", name)]
            self.assertEqual(self.lab("set", "--id", item["id"], "--owner", "me", *arguments)[0], 0)

        fault("status=503", "count=1")
        self.assertEqual(self.request(item)[0], 503)
        self.assertEqual(self.request(item)[0], 200)
        fault("truncate")
        with self.assertRaises(http.client.IncompleteRead):
            self.request(item)
        fault("drop")
        with self.assertRaises((http.client.RemoteDisconnected, ConnectionError)):
            self.request(item)
        fault("delay=1")
        started = time.monotonic()
        self.request(item)
        self.assertGreaterEqual(time.monotonic() - started, 0.9)
        self.assertEqual(self.lab("set", "--id", item["id"], "--owner", "me", "--clear-faults")[0], 0)
        self.assertEqual(self.request(item), (200, b"hello"))
        self.assertEqual([event["status"] for event in self.events(item)], [200, 503, 200, 200, 0, 200, 200])

    def test_files_are_served_as_they_were_at_the_start(self) -> None:
        image = self.root / "app image.bin"
        image.write_bytes(bytes(range(256)) * 1000)
        item = self.start("http", "--file", str(image))
        content = image.read_bytes()
        image.write_bytes(b"new build")
        details = item["files"]["app image.bin"]
        self.assertEqual((details["bytes"], details["sha256"]), (len(content), hashlib.sha256(content).hexdigest()))
        path = details["url"].removeprefix(item["url"])
        self.assertEqual(self.request(item, "GET", path, b""), (200, content))
        self.assertEqual(self.request(item, "GET", "/files/../state.json", b"")[0], 404)

    def test_request_content_is_not_recorded(self) -> None:
        item = self.start("http")
        self.request(item, path="/api?token=abc123", body=b"private-body")
        text = Path(item["events_file"]).read_text(encoding="utf-8")
        self.assertNotIn("abc123", text)
        self.assertNotIn("private-body", text)

    def test_mqtt_fault_is_refused(self) -> None:
        item = self.start("http")
        self.assertEqual(self.lab("set", "--id", item["id"], "--owner", "me", "--fault", "mute")[0], 5)


class MqttTests(FixtureCase):
    def client(self, item: dict, name: str, password: str | None = None, will: str = "") -> mqtt.Client:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=name)
        client.states, client.messages = Queue(), Queue()
        client.on_connect = lambda c, u, f, reason, p: client.states.put(str(reason))
        client.on_subscribe = lambda *_: client.states.put("subscribed")
        client.on_disconnect = lambda *_: client.states.put("disconnected")
        client.on_message = lambda c, u, m: client.messages.put((m.topic, m.payload, m.qos, m.retain))
        client.reconnect_delay_set(1, 1)
        if password:
            client.username_pw_set("device", password)
        if will:
            client.will_set(will, b"gone", 1)
        client.connect(item["bind"], item["port"], keepalive=30)
        client.loop_start()
        self.addCleanup(client.loop_stop)
        self.addCleanup(client.disconnect)
        return client

    def expect(self, client: mqtt.Client, state: str) -> None:
        self.assertEqual(client.states.get(timeout=10), state)

    def test_messages_reach_matching_subscribers(self) -> None:
        item = self.start("mqtt")
        sender = self.client(item, "sender")
        self.expect(sender, "Success")
        sender.publish("lab/kept", b"old", 1, retain=True).wait_for_publish(10)
        receiver = self.client(item, "receiver")
        self.expect(receiver, "Success")
        receiver.subscribe([("lab/+", 1), ("deep/#", 0)])
        self.expect(receiver, "subscribed")
        self.assertEqual(receiver.messages.get(timeout=10), ("lab/kept", b"old", 1, True))
        for topic, qos in (("lab/one", 0), ("lab/one", 1), ("lab/one", 2), ("other/one", 1), ("deep/a/b", 1)):
            sender.publish(topic, b"x" * 300, qos).wait_for_publish(10)
        received = [receiver.messages.get(timeout=10)[::2] for _ in range(4)]
        self.assertEqual(received, [("lab/one", 0), ("lab/one", 1), ("lab/one", 1), ("deep/a/b", 0)])
        with self.assertRaises(Empty):
            receiver.messages.get(timeout=0.3)

    def test_clients_reconnect_after_a_pause(self) -> None:
        item = self.start("mqtt")
        client = self.client(item, "device")
        self.expect(client, "Success")
        code, result = self.lab("set", "--id", item["id"], "--owner", "me", "--pause")
        self.assertEqual((code, result["fixtures"][0]["health"]), (0, "paused"))
        self.expect(client, "disconnected")
        result = self.lab("set", "--id", item["id"], "--owner", "me", "--resume")[1]
        self.assertEqual((result["fixtures"][0]["health"], result["fixtures"][0]["port"]), ("ok", item["port"]))
        self.expect(client, "Success")

    def test_muted_broker_does_not_acknowledge(self) -> None:
        item = self.start("mqtt")
        client = self.client(item, "device")
        self.expect(client, "Success")
        self.lab("set", "--id", item["id"], "--owner", "me", "--fault", "mute")
        message = client.publish("lab/one", b"x", 1)
        message.wait_for_publish(1)
        self.assertFalse(message.is_published())
        # New clients get no answer either, and no last will is delivered.
        late = self.client(item, "late")
        with self.assertRaises(Empty):
            late.states.get(timeout=1)

    def test_stalled_client_is_not_read_and_its_writes_block(self) -> None:
        item = self.start("mqtt")
        other = self.client(item, "other")
        self.expect(other, "Success")
        with socket.create_connection((item["bind"], item["port"]), timeout=2) as device:
            device.sendall(b"\x10\x12\x00\x04MQTT\x04\x02\x00\x00\x00\x06device")
            self.assertEqual(device.recv(4), b"\x20\x02\x00\x00")
            self.lab("set", "--id", item["id"], "--owner", "me", "--fault", "stall=device")
            packet = b"\x30\x83\x08\x00\x01t" + bytes(1024)
            with self.assertRaises(TimeoutError):
                for _ in range(5000):
                    device.sendall(packet)
            # The other clients are not affected.
            other.publish("lab/one", b"x", 1).wait_for_publish(5)
            before = len([event for event in self.events(item) if event["event"] == "publish"])
            self.lab("set", "--id", item["id"], "--owner", "me", "--clear-faults")
            deadline = time.monotonic() + 10
            while len([event for event in self.events(item) if event["event"] == "publish"]) <= before + 3:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.1)

    def test_held_connection_stays_open_after_the_goodbye(self) -> None:
        def ends() -> list[tuple]:
            return [(event["client_id"], event["clean"], event["closed_by"]) for event in self.events(item) if event["event"] == "disconnect"]

        def connect(name: bytes) -> socket.socket:
            connection = socket.create_connection((item["bind"], item["port"]), timeout=5)
            self.addCleanup(connection.close)
            connection.sendall(b"\x10" + bytes([12 + len(name)]) + b"\x00\x04MQTT\x04\x02\x00\x3c" + bytes([0, len(name)]) + name)
            self.assertEqual(connection.recv(10), b"\x20\x02\x00\x00")
            return connection

        item = self.start("mqtt")
        first, second = connect(b"first"), connect(b"second")
        self.lab("set", "--id", item["id"], "--owner", "me", "--fault", "hold")
        for connection in (first, second):
            connection.sendall(b"\xe0\x00")
        first.settimeout(0.5)
        with self.assertRaises(TimeoutError):
            first.recv(10)
        self.assertEqual(ends(), [])
        second.close()
        time.sleep(0.5)
        self.assertEqual(ends(), [("second", True, "client")])
        first.settimeout(5)
        self.lab("set", "--id", item["id"], "--owner", "me", "--pause")
        self.assertEqual(first.recv(10), b"")
        time.sleep(0.2)
        self.assertEqual(ends()[1:], [("first", True, "broker")])

    def test_last_will_is_sent_only_after_an_unclean_end(self) -> None:
        item = self.start("mqtt")
        watcher = self.client(item, "watcher")
        self.expect(watcher, "Success")
        watcher.subscribe("lab/will", 1)
        self.expect(watcher, "subscribed")
        clean = self.client(item, "clean", will="lab/will")
        self.expect(clean, "Success")
        clean.disconnect()
        lost = self.client(item, "lost", will="lab/will")
        self.expect(lost, "Success")
        with self.assertRaises(Empty):
            watcher.messages.get(timeout=0.5)
        lost.socket().shutdown(socket.SHUT_RDWR)
        self.assertEqual(watcher.messages.get(timeout=10)[:2], ("lab/will", b"gone"))
        plain = self.client(item, "plain")
        self.expect(plain, "Success")
        plain.socket().shutdown(socket.SHUT_RDWR)
        self.expect(plain, "disconnected")
        self.expect(plain, "Success")
        ends = {event["client_id"]: event["clean"] for event in self.events(item) if event["event"] == "disconnect"}
        self.assertEqual(ends, {"clean": True, "lost": False, "plain": False})

    def test_credentials_are_checked_and_never_stored(self) -> None:
        with mock.patch.dict(os.environ, {fixtures.USERNAME: "device", fixtures.PASSWORD: PASSWORD}):
            item = self.start("mqtt")
        self.assertTrue(item["authentication"])
        client = self.client(item, f"good-{PASSWORD}", PASSWORD)
        self.expect(client, "Success")
        client.publish(f"lab/{PASSWORD}/token=abc123", b"x", 1).wait_for_publish(10)
        item = fixtures.status(item["id"])[0]
        self.assertEqual(item["clients"], ["good-<redacted>"])
        self.assertNotIn("abc123", Path(item["events_file"]).read_text(encoding="utf-8"))
        self.expect(self.client(item, "bad", "wrong-password"), "Not authorized")
        self.assertNotIn(PASSWORD, json.dumps(item))
        for path in Path(item["events_file"]).parent.iterdir():
            self.assertNotIn(PASSWORD, path.read_text(encoding="utf-8"), path)

    def test_bad_packets_only_end_their_connection(self) -> None:
        item = self.start("mqtt")
        for data in (b"GET / HTTP/1.1\r\n\r\n", b"\x10\x04\x00\xffMQ", b"\x10\xff\xff\xff\xff\x01"):
            with socket.create_connection((item["bind"], item["port"]), timeout=5) as connection:
                connection.sendall(data)
                connection.shutdown(socket.SHUT_WR)
                with contextlib.suppress(ConnectionError):
                    self.assertEqual(connection.recv(10), b"")
        self.assertEqual(fixtures.status(item["id"])[0]["health"], "ok")


if __name__ == "__main__":
    unittest.main()
