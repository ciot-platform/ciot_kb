import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ciot_control  # noqa: E402
import ciot_lab  # noqa: E402
import local_state as lab  # noqa: E402
from ciot_client import RequestTimeout, Transport, TransportError, load_protocol  # noqa: E402

PROTOS_ROOT = os.environ.get("CIOT_PYTHON_PROTOS_ROOT") or str(ROOT.parent / "ciot_c" / "scripts")
PROTOCOL = load_protocol(PROTOS_ROOT)
Msg = PROTOCOL.Msg
TYPES = PROTOCOL.IfaceType
MAC = "aa:bb:cc:00:00:01"
HAS_IDENTITY = "device_id" in PROTOCOL.MsgData.DESCRIPTOR.fields_by_name["sys"].message_type.fields_by_name[
    "info"
].message_type.fields_by_name


class Firmware(Transport):
    """Answers like the testbench, and remembers the requests that change something."""

    request_reply = True

    def __init__(self, kind: str = "uart", hw_type: str = "SYS_HW_ESP32", mac: str = MAC) -> None:
        super().__init__()
        self.kind = kind
        self.hw_type = hw_type
        self.mac = mac
        self.config = PROTOCOL.MsgData().gpio.config
        self.states = bytearray()
        self.requests: list = []
        self.answers: list[bytes] = []
        self.sent = 0
        self.log = b""
        self.reset = [1, 1]
        self.on_restart = self.restart
        self.ignore_sets = False
        self.dead = False
        self.opened = 0

    def open(self, timeout: float) -> None:
        self.opened += 1

    def restart(self) -> None:
        self.reset = [3, 1]

    def take_log(self) -> bytes:
        data, self.log = self.log, b""
        return data

    def receive(self, timeout: float):
        return self.answers.pop(0) if self.answers else None

    def send(self, payload: bytes, timeout: float) -> None:
        self.sent += 1
        if self.dead:
            raise TransportError("no board")
        request = Msg.FromString(payload)
        answer = Msg(id=request.id, iface=request.iface, type=PROTOCOL.MsgType.MSG_TYPE_RESPONSE)
        if request.data.WhichOneof("type") == "get_data":
            self.read(request.iface.type, request.data.get_data.type, answer.data)
        else:
            self.requests.append(request.data)
            if request.data.WhichOneof("type") == "sys":
                self.on_restart()
                raise RequestTimeout("no answer")
            self.change(request.data.gpio)
        self.answers.append(answer.SerializeToString())

    def read(self, iface: int, kind: int, data) -> None:
        status = kind == PROTOCOL.DataType.DATA_TYPE_STATUS
        if iface == TYPES.IFACE_TYPE_CIOT:
            data.ciot.info.ifaces.extend([TYPES.IFACE_TYPE_CIOT, TYPES.IFACE_TYPE_SYS, TYPES.IFACE_TYPE_GPIO])
        elif iface == TYPES.IFACE_TYPE_SYS and status:
            data.sys.status.reset_reason, data.sys.status.reset_count = self.reset
        elif iface == TYPES.IFACE_TYPE_SYS:
            data.sys.info.hw_type = self.hw_type
            if HAS_IDENTITY:
                data.sys.info.device_id = bytes.fromhex(self.mac.replace(":", ""))
        elif status:
            data.gpio.status.states = bytes(self.states)
        else:
            data.gpio.config.CopyFrom(self.config)

    def change(self, gpio) -> None:
        if gpio.WhichOneof("type") == "config":
            self.config.CopyFrom(gpio.config)
            self.states = bytearray(len(gpio.config.pins))
        elif not self.ignore_sets:
            self.states[gpio.request.set_state.num] = gpio.request.set_state.state


class ControlCase(unittest.TestCase):
    target = "esp32"

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state.json"
        self.firmware = Firmware()
        for patcher in (
            mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(self.state)}),
            mock.patch.object(lab, "discover_ports", return_value=[{"port": "PORT1", "usb_instance_id": "USB-1"}]),
            mock.patch.object(ciot_control, "UartTransport", side_effect=lambda *_: self.firmware),
            mock.patch.object(ciot_control, "HttpTransport", side_effect=lambda *_: self.firmware),
            mock.patch("ciot_flash.HttpTransport", side_effect=lambda *_: self.firmware),
            mock.patch.object(ciot_control, "CONNECT_SECONDS", 0),
            mock.patch.object(ciot_control, "RESTART_SECONDS", 0.2),
            mock.patch.object(ciot_control.time, "sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        lab.save_state(self.state, {
            "version": 3,
            "profiles": {},
            "endpoints": {},
            "devices": {"board": {
                "target": self.target,
                "board": "devkit",
                "enabled": True,
                "protected": False,
                "usb_instance_ids": ["USB-1"],
                "autonomy": {"operations": ["gpio", "reset"]},
                "safe_gpio_pins": [4, 5],
                "hardware_id": f"mac-{MAC}",
                "profiles": {"runtime": {"serial": {"port": "PORT1", "baud": 115200}}},
                "endpoints": {"api": {"protocol": "http", "host": "192.0.2.1", "path": "/v1/device"}},
            }},
            "leases": {"board": {"owner": "me", "acquired_at": 0, "expires_at": int(time.time()) + 60}},
        })

    def change(self, **values) -> None:
        state = lab.load_state(self.state)
        state["devices"]["board"].update(values)
        lab.save_state(self.state, state)

    def control(self, action: str, pins=None, device="board", owner="me", **options) -> dict:
        return ciot_control.control(action, device, owner, PROTOCOL, [], pins, **options)

    def assert_blocked(self, result: dict, text: str) -> None:
        self.assertEqual(result["result"], "blocked", result)
        self.assertIn(text, result["reasons"][0])


class RefusalTests(ControlCase):
    def test_unsafe_pin_is_refused_before_any_message(self) -> None:
        self.assert_blocked(self.control("configure", {4: ("output", "disabled"), 6: ("output", "disabled")}), "not declared safe")
        self.assert_blocked(self.control("set", {6: "high"}), "not declared safe")
        self.assertEqual((self.firmware.opened, self.firmware.sent), (0, 0))

    def test_changes_need_grant_and_lease(self) -> None:
        self.assert_blocked(self.control("set", {4: "high"}, owner="other"), "in use by me")
        state = lab.load_state(self.state)
        state["leases"] = {}
        lab.save_state(self.state, state)
        self.assert_blocked(self.control("set", {4: "high"}), "not leased")
        self.assert_blocked(self.control("restart"), "not leased")
        self.assertEqual(self.control("read")["result"], "pass")
        self.change(autonomy={"operations": []})
        self.assert_blocked(self.control("restart"), "not granted")
        self.assertEqual(self.firmware.requests, [])

    def test_checks_are_made_after_the_wait_for_another_operation(self) -> None:
        real = lab.state_lock

        def lock(path: Path):
            if path.parent.name == "locks":
                self.change(safe_gpio_pins=[])
            return real(path)

        with mock.patch.object(lab, "state_lock", lock):
            self.assert_blocked(self.control("set", {4: "high"}), "not declared safe")
        self.assertEqual(self.firmware.sent, 0)

    def test_lease_is_extended_only_by_changes(self) -> None:
        before = lab.load_state(self.state)["leases"]["board"]["expires_at"]
        self.control("read")
        self.assertEqual(lab.load_state(self.state)["leases"]["board"]["expires_at"], before)
        self.control("configure", {4: ("output", "disabled")})
        self.assertGreater(lab.load_state(self.state)["leases"]["board"]["expires_at"], before)

    def test_registered_host_is_not_restarted_and_must_be_a_host(self) -> None:
        self.change(target="linux")
        self.firmware = Firmware("http")
        self.assert_blocked(self.control("restart", kind="http"), "do not come back")
        self.assertEqual(self.firmware.sent, 0)
        self.assert_blocked(self.control("read", kind="http"), "not a host")
        self.firmware = Firmware("http", "SYS_HW_LINUX")
        self.assertEqual(self.control("read", kind="http")["result"], "pass")

    def test_host_rejects_other_computers_boards_and_restart(self) -> None:
        self.assert_blocked(self.control("read", device=None, url="http://192.0.2.1/v1/device"), "on this computer")
        self.assert_blocked(self.control("restart", device=None), "do not come back")
        self.assert_blocked(self.control("set", {64: "high"}, device=None), "not available on a host")
        self.assertEqual(self.firmware.sent, 0)
        self.assert_blocked(self.control("read", device=None), "not a host")


class GpioTests(ControlCase):
    def test_pin_is_selected_by_its_position_and_read_back(self) -> None:
        configured = self.control("configure", {5: ("input", "up"), 4: ("output", "disabled")})
        self.assertEqual((configured["result"], configured["evidence"]), ("pass", "api_reported"), configured)
        result = self.control("set", {4: "high"})
        self.assertEqual(self.firmware.requests[-1].gpio.request.set_state.num, 1)
        self.assertEqual(result["result"], "pass", result)
        self.assertEqual(result["pins"][1], {"pin": 4, "mode": "output", "pull": "disabled", "state": "high"})
        self.assertTrue((Path(result["bundle"]) / "messages.jsonl").is_file())

    def test_unconfigured_or_input_pin_is_never_set(self) -> None:
        self.assert_blocked(self.control("set", {4: "high"}), "not configured as output")
        self.control("configure", {4: ("input", "disabled")})
        self.assert_blocked(self.control("set", {4: "high"}), "not configured as output")
        self.assertEqual(len(self.firmware.requests), 1)

    def test_state_that_did_not_change_fails(self) -> None:
        self.control("configure", {4: ("output", "disabled")})
        self.firmware.ignore_sets = True
        result = self.control("set", {4: "high"})
        self.assertEqual(result["result"], "fail")
        self.assertIn("4 is low, not high", result["reasons"][0])

    def test_pins_used_by_the_firmware_are_not_taken_away(self) -> None:
        self.firmware.config.pins.add(num=12, mode=2)
        self.firmware.states = bytearray(1)
        self.assert_blocked(self.control("configure", {4: ("output", "disabled")}), "not declared safe: 12")
        self.assertEqual(self.firmware.requests, [])

    def test_host_results_are_simulated(self) -> None:
        self.firmware = Firmware("http", "SYS_HW_WIN32")
        result = self.control("configure", {40: ("output", "disabled")}, device=None)
        self.assertEqual((result["result"], result["evidence"]), ("pass", "simulated"), result)

    def test_silent_board_is_blocked(self) -> None:
        self.firmware.dead = True
        self.assert_blocked(self.control("read"), "did not complete")

    @unittest.skipUnless(HAS_IDENTITY, "these protobufs have no device_id")
    def test_network_address_must_belong_to_the_registered_board(self) -> None:
        self.firmware = Firmware("http")
        self.assertEqual(self.control("read", kind="http")["result"], "pass")
        self.firmware.mac = "aa:bb:cc:00:00:02"
        self.assert_blocked(self.control("read", kind="http"), "not the registered one")
        self.firmware.mac = ""
        self.assert_blocked(self.control("read", kind="http"), "cannot be identified")


class NrfGpioTests(ControlCase):
    target = "nrf52-pca10040"

    def setUp(self) -> None:
        super().setUp()
        self.change(hardware_id="nrf-89abcdefcc000001")

    @unittest.skipUnless(HAS_IDENTITY, "these protobufs have no device_id")
    def test_network_address_must_belong_to_the_registered_board(self) -> None:
        self.firmware = Firmware("http", "SYS_HW_NRF52", "010000ccefcdab89")
        self.assertEqual(self.control("read", kind="http")["result"], "pass")
        self.firmware.mac = "020000ccefcdab89"
        self.assert_blocked(self.control("read", kind="http"), "not the registered one")
        self.firmware.mac = ""
        self.assert_blocked(self.control("restart", kind="http"), "cannot be identified")
        self.assertEqual(self.firmware.requests, [])

    def test_nrf_gpio_is_simulated(self) -> None:
        self.firmware = Firmware(hw_type="SYS_HW_NRF52", mac="")
        self.assertEqual(self.control("read")["evidence"], "simulated")


class RestartTests(ControlCase):
    def test_changed_reset_status_proves_the_restart(self) -> None:
        result = self.control("restart")
        self.assertEqual((result["result"], result["evidence"]), ("pass", "api_reported"), result)
        self.assertEqual(result["after"], {"reset_reason": 3, "reset_count": 1})
        self.assertEqual(self.firmware.opened, 1)

    def test_equal_status_needs_the_boot_text(self) -> None:
        self.firmware.reset = [3, 1]
        self.assert_blocked(self.control("restart"), "do not prove")
        self.firmware = Firmware()
        self.firmware.reset = [3, 1]

        def boot() -> None:
            self.firmware.log = b"rst:0xc (SW_CPU_RESET),boot:0x13\n"

        self.firmware.on_restart = boot
        self.assertEqual(self.control("restart")["result"], "pass")

    def test_boot_text_from_before_the_request_is_no_proof(self) -> None:
        self.firmware.reset = [3, 1]
        self.firmware.log = b"rst:0x1 (POWERON_RESET),boot:0x13\n"
        self.firmware.on_restart = lambda: None
        self.assert_blocked(self.control("restart"), "do not prove")

    def test_line_that_began_before_the_request_is_no_proof(self) -> None:
        for before, after in ((b"rst:0x1 (POWERON_RESET)", b",boot:0x13\n"), (b"rst:0x1", b" (POWERON_RESET)\n")):
            with self.subTest(before):
                self.firmware = Firmware()
                self.firmware.reset = [3, 1]
                self.firmware.log = before
                self.firmware.on_restart = lambda: setattr(self.firmware, "log", after)
                self.assert_blocked(self.control("restart"), "do not prove")

    def test_crash_and_silence_fail(self) -> None:
        def crash() -> None:
            self.firmware.reset = [4, 2]

        self.firmware.on_restart = crash
        self.assertIn("reset reason 4", self.control("restart")["reasons"][0])

        def die() -> None:
            self.firmware.dead = True

        self.firmware.on_restart = die
        result = self.control("restart")
        self.assertEqual(result["result"], "fail")
        self.assertIn("did not answer", result["reasons"][0])


class CommandTests(unittest.TestCase):
    def parse(self, *arguments: str):
        return ciot_lab.parser().parse_args(arguments)

    def test_pin_arguments(self) -> None:
        args = self.parse("gpio", "configure", "--host", "--pin", "4=output", "--pin", "5=input:up")
        self.assertEqual(args.pin, [(4, ("output", "disabled")), (5, ("input", "up"))])
        self.assertEqual((args.url, args.device), (ciot_control.HOST_URL, None))
        self.assertEqual(self.parse("gpio", "set", "--device", "a", "--pin", "4=high").pin, [(4, "high")])
        for wrong in ("4=on", "x=high", "4", "-1=high"):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                self.parse("gpio", "set", "--host", f"--pin={wrong}")

    def test_repeated_pin_is_rejected(self) -> None:
        args = self.parse("gpio", "set", "--host", "--pin", "4=high", "--pin", "4=low")
        with mock.patch.object(ciot_lab, "ciot_c_path", return_value=Path(PROTOS_ROOT).parent):
            with self.assertRaisesRegex(ValueError, "only once"):
                ciot_lab.api_control(args)


if __name__ == "__main__":
    unittest.main()
