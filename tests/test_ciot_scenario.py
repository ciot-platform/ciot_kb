import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools")]

import ciot_build  # noqa: E402
import ciot_fixtures  # noqa: E402
import ciot_scenario as runner  # noqa: E402
import local_state as lab  # noqa: E402
from ciot_client import HttpTransport  # noqa: E402
from test_ciot_control import HAS_IDENTITY, PROTOCOL, ControlCase, Firmware  # noqa: E402

BUILD_ID = "12345678-aaaa"
CONFIGURE = {"do": "gpio_configure", "pins": {"${pin1}": "output"}}
SET_HIGH = {"do": "gpio_set", "pins": {"${pin1}": "high"}}


def scenario(*steps: dict, **values) -> dict:
    return {
        "schema": 1, "name": "sample", "suite": "core", "covers": "Something.", "targets": ["esp32"],
        "steps": list(steps) or [{"do": "read", "iface": "SYS", "data": "info"}], **values,
    }


class ValidationTests(unittest.TestCase):
    def check(self, value: dict) -> None:
        runner.validate(value, "sample", PROTOCOL)

    def assert_invalid(self, value: dict, text: str) -> None:
        with self.assertRaises(runner.Invalid) as caught:
            self.check(value)
        self.assertIn(text, str(caught.exception))

    def test_every_scenario_of_the_repository_is_valid(self) -> None:
        for path in runner.SCENARIOS.glob("*.json"):
            with self.subTest(path.name):
                runner.load(path, PROTOCOL)

    def test_file_structure(self) -> None:
        self.check(scenario())
        self.assert_invalid(scenario(schema=2), "unsupported schema")
        self.assert_invalid(scenario(name="other"), "file name")
        self.assert_invalid(scenario(shell="dir"), "unknown fields: shell")
        self.assert_invalid(scenario(targets=["toaster"]), "targets must be")
        self.assert_invalid(scenario(timeout_seconds=0), "timeout_seconds")
        self.assert_invalid(scenario(known_issues=[{"issue": "x"}]), "known_issues")
        broken = {"issue": "x", "targets": ["windows"], "effect": "y", "seen": "("}
        self.assert_invalid(scenario(known_issues=[broken]), "regular expression")

    def test_only_known_steps_and_fields(self) -> None:
        for step, text in (
            ({"do": "shell", "command": "dir"}, "unknown step shell"),
            ({"do": "erase"}, "unknown step erase"),
            ({"do": "read", "iface": "SYS"}, "needs data"),
            ({"do": "read", "iface": "SYS", "data": "info", "command": "dir"}, "has no command"),
            ({"do": "read", "iface": "TOASTER", "data": "info"}, "unknown interface"),
            ({"do": "read", "iface": "SYS", "data": "info", "expect": {"info.color": 1}}, "unknown field"),
            ({"do": "read", "iface": "SYS", "data": "info", "expect_error": "ERR_COLOR"}, "unknown error"),
            ({"do": "read", "iface": "SYS", "data": "${secret}"}, "unknown placeholder"),
            ({"do": "send", "iface": "OTA", "data": {"config": {"link": "x"}}}, "no field link"),
            ({"do": "send", "iface": "OTA", "data": {"config": {"force": "yes"}}}, "OtaCfg.force"),
            ({"do": "expect_log", "pattern": "("}, "step 1"),
            ({"do": "fixture_set", "id": "peer", "online": False}, "was not started"),
        ):
            with self.subTest(step):
                self.assert_invalid(scenario(step), text)

    def test_expectations_must_fit_the_field(self) -> None:
        def read(iface: str, data: str, path: str, value) -> dict:
            return scenario({"do": "read", "iface": iface, "data": data, "expect": {path: value}})

        for case in (
            ("CIOT", "info", "info.ifaces.0", "IFACE_TYPE_CIOT"),
            ("CIOT", "info", "info.version.1", {"min": 1}),
            ("CIOT", "info", "info.ifaces", {"size": 3}),
            ("SYS", "info", "info.features.gpio", {"not": False}),
            ("SYS", "status", "status.lifetime", {"min": 0, "not": {"max": 3}}),
        ):
            with self.subTest(case):
                self.check(read(*case))
        for case, text in (
            (("SYS", "status", "status.lifetime.0", 1), "not a list"),
            (("CIOT", "info", "info.ifaces", 1), "needs an index"),
            (("CIOT", "info", "info.ifaces.0", "IFACE_TYPE_TOASTER"), "has no value"),
            (("CIOT", "info", "info.ifaces.0", {"not": "IFACE_TYPE_TOASTER"}), "has no value"),
            (("CIOT", "info", "info", {"not": 1}), "cannot be used"),
            (("SYS", "status", "status.lifetime", {"hex": "00"}), "cannot be used"),
            (("SYS", "status", "status.lifetime", {"min": "1"}), "needs a number"),
            (("SYS", "status", "status.lifetime", {"not": {"not": "x"}}), "expected a number"),
            (("SYS", "info", "info.features.gpio", 1), "true or false"),
            (("SYS", "info", "info.hw_name", {"min": 1}), "cannot be used"),
            (("SYS", "info", "info.hw_name", {"match": "("}), "expectation for info.hw_name"),
            (("CIOT", "info", "info.version", {"ip": "1.2.3"}), "invalid bytes"),
            (("CIOT", "info", "info.version", {"size": 1.5}), "whole number"),
        ):
            with self.subTest(case):
                self.assert_invalid(read(*case), text)

    def test_counts_must_be_whole_numbers(self) -> None:
        burst = {"do": "burst", "iface": "SYS", "data": "info", "count": 4, "min_ok": 1}
        self.check(scenario(burst))
        for change in ({"count": 4.5}, {"min_ok": 5}, {"over": "WIFI", "port": 80.5}):
            with self.subTest(change):
                self.assert_invalid(scenario({**burst, **change}), "whole number")
        self.assert_invalid(scenario({**CONFIGURE, "blink_ms": 500.5}), "whole number")
        broker = {"do": "fixture_start", "id": "broker", "kind": "mqtt"}
        flood = {"do": "flood", "iface": "SYS", "data": "info", "count": 5, "via": {"fixture": "broker", "pub": "a", "sub": "b"}}
        self.check(scenario(broker, flood, burst))
        self.assert_invalid(scenario(broker, {**flood, "count": 0}, burst), "whole number")
        # It does not wait for the answers, so it proves nothing.
        self.assert_invalid(scenario(broker, flood), "no step proves anything")

    def test_references_are_checked_for_each_kind_of_target(self) -> None:
        both = ["esp32", "windows"]
        start = {"do": "fixture_start", "id": "peer", "kind": "http"}
        events = {"do": "fixture_events", "id": "peer", "event": "request", "max": 0}
        self.check(scenario({**start, "on": "board"}, {**start, "on": "host"}, events, targets=both))
        self.assert_invalid(scenario({**start, "on": "board"}, events, targets=both), "step 2: fixture peer was not started")
        send = {"do": "send", "iface": "OTA", "data": {"config": {"url": "${peer.url}"}}}
        self.assert_invalid(scenario({**start, "on": "host"}, send, targets=both), "unknown placeholder")
        self.assert_invalid(scenario(events, {**start, "on": "host"}, targets=["esp32"]), "was not started")
        self.assert_invalid(scenario({**start, "on": "host"}, targets=["esp32"]), "no target runs")

    def test_steps_with_their_own_checks_cannot_be_bypassed(self) -> None:
        self.assert_invalid(scenario({"do": "send", "iface": "SYS", "data": {"request": {"cmd": "SYS_REQ_CMD_RESTART"}}}), "use restart")
        self.assert_invalid(scenario({"do": "send", "iface": "GPIO", "data": {"config": {}}}), "use gpio_configure")
        self.assert_invalid(scenario({"do": "gpio_set", "pins": {"6": "high"}}), "pins must be")
        self.assert_invalid(scenario({"do": "send", "iface": "UART", "data": {"config": {"num": 1}}}), "must name rx")

    def test_a_scenario_must_prove_something_on_each_target(self) -> None:
        self.assert_invalid(scenario({"do": "build"}, {"do": "deploy"}), "no step proves anything on esp32")
        check = {"do": "read", "iface": "SYS", "data": "info", "on": "board"}
        self.assert_invalid(scenario(check, targets=["esp32", "windows"]), "proves anything on windows")
        self.assert_invalid(scenario({"do": "restart"}, {"do": "read", "iface": "SYS", "data": "info"}, targets=["windows"]), "needs a board")


class ValueTests(unittest.TestCase):
    def test_absent_data_never_matches(self) -> None:
        data = PROTOCOL.MsgData()
        data.mqtt_client.status.state = 0
        found = runner.field_value(data.mqtt_client, "status.state")
        self.assertTrue(runner.matches(found, "MQTT_CLIENT_STATE_DISCONNECTED"))
        self.assertIsNone(runner.field_value(data.mqtt_client, "config.qos"))
        self.assertIsNone(runner.field_value(data.mqtt_client, "status.error.code"))
        self.assertFalse(runner.matches(None, 0))
        self.assertFalse(runner.matches(None, {"not": 1}))

    def test_matchers(self) -> None:
        self.assertTrue(runner.matches(5, {"min": 5, "max": 5}))
        self.assertFalse(runner.matches(5, {"min": 6}))
        self.assertFalse(runner.matches("a", {"not": "a"}))
        self.assertTrue(runner.matches(b"\xc0\x00\x02\x01", {"ip": "192.0.2.1"}))
        self.assertTrue(runner.matches(b"hello", "hello"))
        self.assertTrue(runner.matches(b"hello", {"size": 5, "match": "^he"}))
        for expected in ({"hex": "00"}, {"ip": "192.0.2.1"}, {"min": 1}, {"size": 1}):
            self.assertFalse(runner.matches("x" if "min" in expected else 1, expected), expected)


class BurstTests(unittest.TestCase):
    def burst(self, answers: list[str], **limits) -> dict:
        """Run the step against a server that gives each request the next answer."""
        queue = list(answers)
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                request = PROTOCOL.Msg.FromString(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    kind = queue.pop()
                self.send_response(200 if kind in ("ok", "other") else 503)
                if kind == "busy":
                    self.send_header("Retry-After", "1")
                self.end_headers()
                if kind in ("ok", "other"):
                    self.wfile.write(PROTOCOL.Msg(id=request.id + (kind == "other")).SerializeToString())

            def log_message(self, *_args) -> None:
                pass

        class Server(ThreadingHTTPServer):
            request_queue_size = 32

        server = Server(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        session = SimpleNamespace(
            client=SimpleNamespace(transport=HttpTransport(f"http://127.0.0.1:{server.server_port}/")),
            ids={PROTOCOL.IfaceType.Value("IFACE_TYPE_SYS"): 1},
        )
        fake = SimpleNamespace(current=lambda: session, protocol=PROTOCOL)
        details: dict = {}
        step = {"iface": "SYS", "data": "info", "count": len(answers), **limits}
        runner.Runner.do_burst(fake, step, details)
        return details["answers"]

    def test_every_answer_must_belong_to_its_request(self) -> None:
        self.assertEqual(self.burst(["ok", "ok", "busy"], min_ok=1, min_busy=1), {"busy": 1, "ok": 2})
        with self.assertRaisesRegex(runner.Failed, "answer to request"):
            self.burst(["ok", "other"])
        with self.assertRaisesRegex(runner.Failed, "without Retry-After"):
            self.burst(["ok", "bare"])
        with self.assertRaisesRegex(runner.Failed, "answers were ok"):
            self.burst(["busy", "busy"], min_ok=1)

    def test_requests_that_did_not_collide_prove_nothing(self) -> None:
        with self.assertRaisesRegex(runner.Refused, "did not collide"):
            self.burst(["ok", "ok"], min_busy=1)


class RunnerTests(ControlCase):
    def setUp(self) -> None:
        super().setUp()
        self.firmware = TestbenchFirmware()
        self.operations: list[str] = []
        self.configs: list[str | None] = []
        self.operate_result = {"result": "pass", "reasons": [], "bundle": "x"}
        self.change(autonomy={"operations": ["flash", "gpio", "reset"]})
        self.profiles: list[str] = []
        self.services = SimpleNamespace(
            protocol=PROTOCOL, known=[], build_reasons=lambda target: [], build=self.build, operate=self.operate,
            program_reasons=lambda target: [],
            repository=lambda: {"path": "p", "commit": "c", "dirty": False}, wifi=lambda: None,
        )
        if not HAS_IDENTITY:
            patcher = mock.patch.object(runner.Runner, "running_build", return_value=BUILD_ID)
            patcher.start()
            self.addCleanup(patcher.stop)

    def build(self, target: str, project: str, seconds: float, config: str | None = None) -> dict:
        self.operations.append("build")
        self.configs.append(config)
        path = lab.state_path().parent / "builds" / ciot_build.output_name(target, project, config) / "manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        manifest = {"result": "pass", "build_id": BUILD_ID, "source": self.services.repository(), "artifacts": [], "reasons": []}
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return manifest

    def operate(self, operation: str, device_id: str, owner: str, profile: str, manifest: Path) -> dict:
        self.operations.append(operation)
        self.profiles.append(profile)
        return self.operate_result

    def play(self, *steps: dict, options: runner.Options | None = None, **values) -> dict:
        value = scenario({"do": "build"}, {"do": "deploy"}, *steps, **values)
        runner.validate(value, "sample", PROTOCOL)
        options = options or runner.Options("esp32", "board", "me")
        return runner.run_scenario({**value, "sha256": "0"}, options, self.services)

    def leases(self) -> dict:
        return lab.load_state(self.state)["leases"]

    def test_pass_has_evidence_and_leaves_a_clean_board(self) -> None:
        result = self.play(CONFIGURE, SET_HIGH)
        self.assertEqual(result["result"], "pass", result)
        self.assertEqual(result["evidence"], ["api_reported"])
        self.assertEqual(self.operations, ["build", "flash", "reset"])
        self.assertTrue((Path(result["bundle"]) / "summary.json").is_file())
        # The session had this lease before, so it keeps it.
        self.assertIn("board", self.leases())

    def test_programming_uses_the_selected_serial_profile(self) -> None:
        serial = {"serial": {"port": "PORT1", "baud": 115200}}
        self.change(profiles={"lab": serial})
        self.assert_blocked(self.play(CONFIGURE), "no saved serial profile runtime")
        for transport, profile in (("uart", "lab"), ("http", "api")):
            options = runner.Options("esp32", "board", "me", transport=transport, profile=profile)
            if transport == "http":
                self.assert_blocked(self.play(CONFIGURE, options=options), "no test Wi-Fi network")
                self.services.wifi = lambda: ("net", "a test value")
                self.assert_blocked(self.play(CONFIGURE, options=options), "no saved serial profile runtime")
                self.change(profiles={"runtime": serial})
                self.firmware.kind = "http"
            self.profiles.clear()
            if transport == "uart" or HAS_IDENTITY:
                self.assertEqual(self.play(CONFIGURE, options=options)["result"], "pass")
                self.assertEqual(set(self.profiles), {"lab" if transport == "uart" else "runtime"})
                self.assertEqual(self.configs[-1], runner.NETWORK_CONFIG if transport == "http" else None)

    def test_a_step_can_be_limited_to_one_transport(self) -> None:
        steps = [{"do": "restart", "transport": "uart"}, {"do": "wait", "seconds": 1}]
        self.assertEqual(runner.active(steps, "esp32", "uart"), steps)
        self.assertEqual(runner.active(steps, "esp32", "http"), steps[1:])
        self.assertEqual(runner.active(steps, "windows", "uart"), steps[1:])
        with self.assertRaisesRegex(runner.Invalid, "over http"):
            runner.validate(scenario({"do": "build"}, {**CONFIGURE, "transport": "uart"}), "sample", PROTOCOL)

    def test_missing_programmer_is_blocked_before_the_build(self) -> None:
        self.services.program_reasons = lambda target: ["esptool was not found"]
        self.assert_blocked(self.play(CONFIGURE), "esptool was not found")
        self.assertEqual(self.operations, [])

    def test_a_withdrawn_grant_stops_the_next_change(self) -> None:
        real = runner.ciot_control.configure

        def configure(*args) -> None:
            real(*args)
            self.change(safe_gpio_pins=[5])

        with mock.patch.object(runner.ciot_control, "configure", side_effect=configure):
            result = self.play(CONFIGURE, SET_HIGH, cleanup=[CONFIGURE])
        self.assertEqual(result["result"], "blocked", result)
        self.assertEqual([step["result"] for step in result["steps"]], ["pass", "pass", "pass", "blocked", "blocked"])
        self.assertEqual(sum(item.WhichOneof("type") == "gpio" for item in self.firmware.requests), 1)

    def test_cleanup_runs_after_the_connection_was_lost(self) -> None:
        self.change(autonomy={"operations": ["flash", "gpio", "reset"]})
        results = iter(["pass", "fail", "pass"])
        self.services.operate = lambda operation, *_: {"result": next(results), "reasons": ["lost"], "bundle": ""}
        fixture = {"id": "f1", "url": "http://x", "bind": "x", "port": 1, "files": {}, "events_file": str(self.state) + ".none"}
        start = {"do": "fixture_start", "id": "peer", "kind": "http"}
        late = {"do": "fixture_start", "id": "late", "kind": "http"}
        cleanup = [CONFIGURE, {"do": "fixture_set", "id": "late", "online": True}, {"do": "fixture_set", "id": "peer", "online": True}]
        options = runner.Options("esp32", "board", "me", bind="192.0.2.9")
        with mock.patch.object(ciot_fixtures, "start", return_value=fixture), mock.patch.object(
            ciot_fixtures, "stop"
        ) as stop, mock.patch.object(ciot_fixtures, "change") as change:
            result = self.play(start, {"do": "reset"}, late, CONFIGURE, cleanup=cleanup, options=options)
        self.assertEqual(result["result"], "fail", result)
        self.assertEqual([step["result"] for step in result["steps"]][-3:], ["blocked", "blocked", "pass"])
        change.assert_called_once()
        stop.assert_called_once_with("f1", "me")

    def test_step_that_ends_too_late_does_not_pass(self) -> None:
        result = self.play(CONFIGURE, {"do": "wait", "seconds": 60}, timeout_seconds=2)
        self.assertEqual(result["result"], "fail", result)
        self.assertIn("ended during this step", " ".join(result["reasons"]))

    def test_unavailable_lock_is_blocked(self) -> None:
        with mock.patch.object(lab, "state_lock", side_effect=OSError("the lock is held")):
            self.assert_blocked(self.play(CONFIGURE), "the lock is held")

    def test_waiting_for_a_build_does_not_hide_a_boot_loop(self) -> None:
        self.assertEqual(self.boots({"do": "check_build", "within": 1}), self.boots())

    def boots(self, *steps: dict) -> int:
        seen = []
        finish = runner.Run.finish

        def record(run, *args):
            seen.append(run.recorder.requested_boots)
            return finish(run, *args)

        with mock.patch.object(runner.Run, "finish", record):
            self.play(CONFIGURE, *steps)
        return seen[0]

    def test_new_lease_is_released(self) -> None:
        state = lab.load_state(self.state)
        state["leases"] = {}
        lab.save_state(self.state, state)
        self.assertEqual(self.play(CONFIGURE)["result"], "pass")
        self.assertEqual(self.leases(), {})

    def test_defect_is_a_failure_and_cleanup_still_runs(self) -> None:
        self.firmware.ignore_sets = True
        issue = {"issue": "a/b#1", "targets": ["esp32"], "effect": "The state does not change."}
        result = self.play(CONFIGURE, SET_HIGH, CONFIGURE, cleanup=[CONFIGURE], known_issues=[issue])
        self.assertEqual(result["result"], "fail", result)
        self.assertEqual(result["known_issues"], [issue])
        self.assertEqual([step["step"] for step in result["steps"]][-2:], ["step 4 (gpio_set)", "cleanup step 1 (gpio_configure)"])
        self.assertEqual(self.operations[-1], "reset")

    def test_missing_resources_are_blocked_before_the_board_is_touched(self) -> None:
        cases = (
            ({"autonomy": {"operations": ["flash"]}}, "not granted"),
            ({"safe_gpio_pins": []}, "safe GPIO pins"),
            ({"protected": True}, "protected"),
        )
        for values, text in cases:
            with self.subTest(text):
                before = lab.load_state(self.state)["devices"]["board"]
                self.change(**values)
                result = self.play(CONFIGURE)
                self.assertEqual(result["result"], "blocked", result)
                self.assertIn(text, " ".join(result["reasons"]))
                self.change(**{"protected": False, **{key: before[key] for key in values if key in before}})
        self.assertEqual((self.operations, self.firmware.opened), ([], 0))

    def test_missing_input_fixture_address_and_wifi_are_blocked(self) -> None:
        self.change(autonomy={"operations": ["flash", "gpio", "reset", "configure"]})
        wifi = {"do": "send", "iface": "WIFI", "data": {"config": {"ssid": "${wifi.ssid}", "password": "${inputs.pass}"}}}
        fixture = {"do": "fixture_start", "id": "peer", "kind": "http"}
        result = self.play(fixture, wifi, inputs={"pass": "A test value."})
        self.assertEqual(result["result"], "blocked")
        for text in ("--bind", "input pass is missing", "no test Wi-Fi"):
            self.assertIn(text, " ".join(result["reasons"]))
        self.assertEqual(self.operations, [])

    def test_uart_pins_must_be_safe(self) -> None:
        self.change(autonomy={"operations": ["flash", "gpio", "reset", "configure"]})
        pins = {"rx": 6, "tx": 4, "rts": -1, "cts": -1}
        result = self.play({"do": "send", "iface": "UART", "data": {"config": {"num": 1, "gpio": pins}}})
        self.assertEqual(result["result"], "blocked", result)
        self.assertIn("not declared safe", " ".join(result["reasons"]))

    def test_other_target_is_not_applicable(self) -> None:
        value = {**scenario(), "sha256": "0"}
        result = runner.run_scenario(value, runner.Options("windows"), self.services)
        self.assertEqual(result["result"], "not_applicable")

    def test_wrong_running_build_is_a_failure(self) -> None:
        with mock.patch.object(runner.Runner, "running_build", return_value="older"):
            result = self.play(CONFIGURE)
        self.assertEqual(result["result"], "fail", result)
        self.assertIn("older is running", result["reasons"][0])

    def test_unknown_running_build_is_blocked(self) -> None:
        with mock.patch.object(runner.Runner, "running_build", return_value=""):
            self.assert_blocked(self.play(CONFIGURE), "does not report a build ID")

    def test_timeout_and_interruption_still_clean_up(self) -> None:
        with mock.patch.object(runner.ciot_control, "configure", side_effect=KeyboardInterrupt):
            result = self.play(CONFIGURE)
        self.assert_blocked(result, "interrupted")
        self.assertEqual(self.operations[-1], "reset")

        def slow(*args) -> None:
            configure(*args)
            self.clock += 1000

        self.clock = 0.0
        configure, real = runner.ciot_control.configure, time.monotonic
        with mock.patch.object(runner.ciot_control, "configure", side_effect=slow), mock.patch.object(
            runner.time, "monotonic", side_effect=lambda: real() + self.clock
        ):
            result = self.play({**CONFIGURE}, SET_HIGH, timeout_seconds=600)
        self.assertEqual(result["result"], "fail", result)
        self.assertIn("time of the scenario ended", " ".join(result["reasons"]))
        self.assertEqual(self.operations[-1], "reset")

    def test_failed_cleanup_is_not_a_pass(self) -> None:
        def operate(operation: str, *_) -> dict:
            passed = operation == "flash"
            return {"result": "pass" if passed else "fail", "reasons": [] if passed else ["no answer"], "bundle": ""}

        self.services.operate = operate
        self.assert_blocked(self.play(CONFIGURE), "cleanup: reset: no answer")

    def test_fixture_is_stopped_and_its_events_are_evidence(self) -> None:
        value = scenario({"do": "build"}, {"do": "deploy"}, {"do": "fixture_start", "id": "peer", "kind": "http"},
                         {"do": "fixture_events", "id": "peer", "event": "request", "max": 0})
        options = runner.Options("esp32", "board", "me", bind="192.0.2.9")
        fixture = {"id": "f1", "url": "http://x", "bind": "x", "port": 1, "files": {}, "events_file": str(self.state) + ".none"}
        start = mock.patch.object(ciot_fixtures, "start", return_value=fixture)
        with start, mock.patch.object(ciot_fixtures, "stop") as stop:
            result = runner.run_scenario({**value, "sha256": "0"}, options, self.services)
        self.assertEqual(result["evidence"], ["observed"], result)
        stop.assert_called_once_with("f1", "me")

    def test_build_is_reused_only_for_the_same_clean_commit(self) -> None:
        self.build("esp32", runner.TESTBENCH["esp32"], 0)
        self.operations.clear()
        options = runner.Options("esp32", "board", "me", reuse_build=True)
        value = {**scenario({"do": "build"}, {"do": "deploy"}, CONFIGURE), "sha256": "0"}
        self.assertEqual(runner.run_scenario(value, options, self.services)["result"], "pass")
        self.assertEqual(self.operations, ["reset"])
        self.services.repository = lambda: {"path": "p", "commit": "c", "dirty": True}
        runner.run_scenario(value, options, self.services)
        self.assertIn("build", self.operations)

    def test_only_the_first_flash_forgets_the_faults_seen_so_far(self) -> None:
        real = runner.Runner.program_board

        def program_board(self: runner.Runner, operation: str, details: dict) -> None:
            self.run.recorder.feed(b"Guru Meditation Error: Core 0 panic'ed\n")
            real(self, operation, details)

        with mock.patch.object(runner.Runner, "program_board", program_board):
            result = self.play(CONFIGURE)
            again = self.play(CONFIGURE, {"do": "deploy"})
        # The restart of the cleanup comes after the firmware under test, so its fault counts.
        self.assertEqual((result["result"], len(result["faults"])), ("fail", 1))
        self.assertEqual(result["steps"][1]["details"]["faults_of_previous_firmware"], 1)
        self.assertEqual((again["result"], len(again["faults"])), ("fail", 2))

    def test_only_the_boards_with_a_network_build_use_it(self) -> None:
        for target, expected in (("esp32", runner.NETWORK_CONFIG), ("esp32s3", runner.NETWORK_CONFIG), ("esp8266", None)):
            self.assertEqual(runner.configuration(runner.Options(target, "board", "me", transport="http")), expected)


class TestbenchFirmware(Firmware):
    __test__ = False

    def read(self, iface: int, kind: int, data) -> None:
        super().read(iface, kind, data)
        if HAS_IDENTITY and data.WhichOneof("type") == "sys" and data.sys.WhichOneof("type") == "info":
            data.sys.info.build_id = BUILD_ID


if __name__ == "__main__":
    unittest.main()
