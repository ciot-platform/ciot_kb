import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import ciot_flash  # noqa: E402
import local_state as lab  # noqa: E402
from ciot_build import sha256  # noqa: E402
from ciot_client import Redactor, RequestTimeout, Response, TransportError  # noqa: E402
from ciot_run import Recorder  # noqa: E402

MAC = "aa:bb:cc:00:00:01"
ESPTOOL = {"esptool": ["esptool"], "nrfjprog": ["nrfjprog"]}


def esp_output(chip: str = "ESP32", mac: str = MAC) -> str:
    return f"Detecting chip type... Unsupported detection protocol\nDetecting chip type... {chip}\nChip is {chip}\nMAC: {mac}\n"


class Board:
    """Stands in for esptool and nrfjprog, and remembers what they were asked to do."""

    def __init__(self, chip: str = "ESP32", mac: str = MAC, fail: str = "", errors: dict | None = None) -> None:
        self.chip, self.mac, self.fail = chip, mac, fail
        self.errors = errors or {}
        self.commands: list[list[str]] = []
        self.written: list[bytes] = []

    def __call__(self, command: list[str], timeout: float) -> tuple[int, str]:
        self.commands.append(command)
        for name, error in self.errors.items():
            if name in command:
                raise error
        if self.fail == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        if self.fail and self.fail in command:
            return 2, "A fatal error occurred: no connection\n"
        self.written += [Path(item).read_bytes() for item in command if item.endswith((".bin", ".hex"))]
        if "--com" in command:
            return 0, "111    PORT9    VCOM0\n222    PORT1    VCOM0\n"
        if "--deviceversion" in command:
            return 0, "NRF52832_xxAA_REV2\n"
        if "--memrd" in command:
            return 0, f"0x10000060: {self.mac.replace(':', '')[-8:].upper()} 89ABCDEF   |........|\n"
        return 0, esp_output(self.chip, self.mac)

    def steps(self) -> list[str]:
        names = (
            "chip_id", "erase_flash", "write_flash",
            "--com", "--deviceversion", "--memrd", "--eraseall", "--program", "--reset",
        )
        return [name for command in self.commands for name in names if name in command]


class FlashCase(unittest.TestCase):
    target = "esp32"
    recovery = "esptool-uart"

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state.json"
        self.patch(mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(self.state)}))
        self.patch(mock.patch.object(lab, "discover_ports", return_value=[{"port": "PORT1", "usb_instance_id": "USB-1"}]))
        self.health = self.patch(mock.patch.object(ciot_flash, "wait_for_core"))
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
                "autonomy": {"operations": ["erase", "flash", "recover", "reset"]},
                "recovery": self.recovery,
                "profiles": {"runtime": {"serial": {"port": "PORT1", "baud": 115200}}},
            }},
            "leases": {"board": {"owner": "me", "acquired_at": 0, "expires_at": int(time.time()) + 60}},
        })
        self.manifest = self.build(self.target)

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def build(self, target: str, **configuration) -> Path:
        folder = self.root / "build"
        folder.mkdir(exist_ok=True)
        app = folder / "app.bin"
        app.write_bytes(b"application")
        settings = {"flash_mode": "dio", "flash_freq": "40m", "flash_size": "4MB"}
        manifest = {
            "result": "pass",
            "target": target,
            "source": {"commit": "abc"},
            "configuration": {"flash_settings": settings, "irreversible": [], **configuration},
            "artifacts": [
                {"role": "flash", "path": str(app), "sha256": sha256(app), "offset": "0x10000"},
                {"role": "elf", "path": str(folder / "app.elf"), "sha256": "0"},
            ],
        }
        path = folder / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def change(self, **values) -> None:
        state = lab.load_state(self.state)
        state["devices"]["board"].update(values)
        lab.save_state(self.state, state)

    def device(self) -> dict:
        return lab.load_state(self.state)["devices"]["board"]

    def operate(self, operation: str, board: Board, owner: str = "me", **options) -> dict:
        if operation == "flash":
            options.setdefault("manifest_path", self.manifest)
        with mock.patch.object(ciot_flash, "run_tool", board):
            return ciot_flash.operate(operation, "board", owner, "runtime", ESPTOOL, [], **options)

    def assert_untouched(self, result: dict, board: Board, text: str) -> None:
        self.assertEqual(result["result"], "blocked")
        self.assertIn(text, result["reasons"][0])
        self.assertEqual(board.commands, [])


class RefusalTests(FlashCase):
    def test_board_without_grant_or_lease_is_never_touched(self) -> None:
        board = Board()
        for operation in ("flash", "reset", "erase", "recover"):
            self.assert_untouched(self.operate(operation, board, owner="other"), board, "in use by me")
        self.change(autonomy={"operations": []})
        for operation in ("flash", "reset", "erase", "recover"):
            self.assert_untouched(self.operate(operation, board), board, "not granted")
        self.change(autonomy={"operations": ["flash"]})
        state = lab.load_state(self.state)
        state["leases"]["board"]["expires_at"] = 1
        lab.save_state(self.state, state)
        self.assert_untouched(self.operate("flash", board), board, "not leased by me")

    def test_protected_or_unbound_board_is_not_touched(self) -> None:
        board = Board()
        self.change(protected=True)
        self.assert_untouched(self.operate("flash", board), board, "protected")
        self.change(protected=False, usb_instance_ids=["USB-2"])
        self.assert_untouched(self.operate("flash", board), board, "does not match")

    def test_checks_are_made_after_the_wait_for_another_operation(self) -> None:
        board = Board()
        real = lab.state_lock

        def lock(path: Path):
            if path.parent.name == "locks":
                self.change(needs_human={"reason": "recovery failed"})
            return real(path)

        with mock.patch.object(lab, "state_lock", lock):
            self.assert_untouched(self.operate("reset", board), board, "needs a person")

    def test_missing_pyserial_is_found_before_the_board_is_touched(self) -> None:
        self.operate("flash", Board(), keep=True)
        board = Board()
        with mock.patch.object(ciot_flash.importlib.util, "find_spec", return_value=None):
            self.assert_untouched(self.operate("recover", board), board, "pyserial")
            self.assert_untouched(self.operate("flash", board, keep=True), board, "pyserial")
            self.assertEqual(self.operate("flash", board)["result"], "pass")
        self.assertNotIn("needs_human", self.device())

    def test_unusable_image_is_refused_before_the_board_is_touched(self) -> None:
        board = Board()
        self.assert_untouched(self.operate("flash", board, manifest_path=self.build("esp32s3")), board, "built for esp32s3")
        efuses = self.build("esp32", irreversible=["SECURE_BOOT"])
        self.assert_untouched(self.operate("flash", board, manifest_path=efuses), board, "SECURE_BOOT")
        unknown = self.build("esp32", irreversible=None)
        self.assert_untouched(self.operate("flash", board, manifest_path=unknown), board, "build it again")
        self.assert_untouched(self.operate("flash", board, manifest_path=self.root / "none.json"), board, "no image")
        self.build("esp32")
        (self.root / "build" / "app.bin").write_bytes(b"changed")
        self.assert_untouched(self.operate("flash", board), board, "not the file described")

    def test_other_chip_or_other_board_is_not_written(self) -> None:
        board = Board(chip="ESP32-S3 (QFN56)")
        self.assertIn("esp32s3", self.operate("flash", board)["reasons"][0])
        self.assertEqual(board.steps(), ["chip_id"])
        self.change(hardware_id="mac-aa:bb:cc:00:00:02")
        board = Board()
        self.assertEqual(self.operate("erase", board)["result"], "blocked")
        self.assertEqual(board.steps(), ["chip_id"])

    def test_board_known_under_another_name_is_not_written(self) -> None:
        state = lab.load_state(self.state)
        state["devices"]["gateway"] = {"target": "esp32", "protected": True, "hardware_id": f"mac-{MAC}"}
        lab.save_state(self.state, state)
        board = Board()
        self.assertIn("device gateway", self.operate("flash", board)["reasons"][0])
        self.assertEqual(board.steps(), ["chip_id"])


class EspTests(FlashCase):
    def test_flash_writes_the_verified_copy_and_keeps_the_evidence(self) -> None:
        board = Board()
        result = self.operate("flash", board)
        self.assertEqual((result["result"], result["reasons"]), ("pass", []))
        self.assertEqual(board.steps(), ["chip_id", "write_flash"])
        self.assertEqual(board.written, [b"application"])
        command = board.commands[-1]
        self.assertEqual(command[command.index("--chip") + 1], "esp32")
        self.assertEqual(command[command.index("--flash_mode") + 1], "dio")
        self.assertEqual(command[-2], "0x10000")
        self.assertNotIn("--force", command)
        self.assertEqual(self.device()["hardware_id"], f"mac-{MAC}")
        self.assertTrue((Path(result["bundle"]) / "build.json").is_file())
        self.assertIn("write_flash", (Path(result["bundle"]) / "output.log").read_text(encoding="utf-8"))
        lease = lab.load_state(self.state)["leases"]["board"]
        self.assertGreater(lease["expires_at"], time.time() + ciot_flash.OPERATION_SECONDS - 60)
        self.health.assert_not_called()

    def test_reset_and_erase_do_only_that(self) -> None:
        for operation, steps in (("reset", ["chip_id"]), ("erase", ["chip_id", "erase_flash"])):
            board = Board()
            self.assertEqual(self.operate(operation, board)["result"], "pass")
            self.assertEqual(board.steps(), steps)

    def test_recover_uses_the_image_that_was_proven_on_the_board(self) -> None:
        board = Board()
        self.assert_untouched(self.operate("recover", board), board, "no image")
        self.assertTrue(self.operate("flash", board, keep=True)["known_good_saved"])
        (self.root / "build" / "app.bin").write_bytes(b"hangs")
        board = Board()
        self.assertEqual(self.operate("recover", board)["result"], "pass")
        self.assertEqual(board.steps(), ["chip_id", "erase_flash", "write_flash"])
        self.assertEqual(board.written, [b"application"])
        self.assertNotIn("needs_human", self.device())

    def test_unhealthy_image_does_not_replace_the_known_good_one(self) -> None:
        self.operate("flash", Board(), keep=True)
        before = ciot_flash.known_good_manifest("board").read_bytes()
        self.health.side_effect = ciot_flash.Failed("silent")
        result = self.operate("flash", Board(), keep=True, manifest_path=self.build("esp32", other=True))
        self.assertEqual((result["result"], result["known_good_saved"]), ("fail", False))
        self.assertEqual(ciot_flash.known_good_manifest("board").read_bytes(), before)
        self.assertNotIn("needs_human", self.device())

    def test_failed_recovery_stops_further_use(self) -> None:
        self.operate("flash", Board(), keep=True)
        for problem in ("chip_id", "write_flash", "timeout", "health"):
            with self.subTest(problem=problem):
                self.change(needs_human=None)
                self.health.side_effect = ciot_flash.Failed("silent") if problem == "health" else None
                result = self.operate("recover", Board(fail="" if problem == "health" else problem))
                self.assertEqual((result["result"], result["needs_human"]), ("fail", True))
                self.assertIn("recovery failed", self.device()["needs_human"]["reason"])
                board = Board()
                self.assert_untouched(self.operate("reset", board), board, "needs a person")
                refusal = lab.device_refusal(lab.load_state(self.state), "board", "monitor", "me", None, [])
                self.assertEqual(refusal[0], 4)

    def test_unfinished_recovery_stops_further_use(self) -> None:
        self.operate("flash", Board(), keep=True)
        for error, step, result in (
            (KeyboardInterrupt(), "write_flash", "blocked"),
            (KeyboardInterrupt(), "erase_flash", "blocked"),
            (FileNotFoundError("esptool"), "write_flash", "fail"),
        ):
            with self.subTest(step=step, error=error):
                self.change(needs_human=None)
                summary = self.operate("recover", Board(errors={step: error}))
                self.assertEqual((summary["result"], summary["needs_human"]), (result, True))
                self.assertIn("did not finish", self.device()["needs_human"]["reason"])

    def test_recovery_that_changed_nothing_leaves_the_board_usable(self) -> None:
        self.operate("flash", Board(), keep=True)
        for error in (KeyboardInterrupt(), FileNotFoundError("esptool")):
            summary = self.operate("recover", Board(errors={"chip_id": error}))
            self.assertEqual((summary["result"], summary["needs_human"]), ("blocked", False))
            self.assertNotIn("needs_human", self.device())

    def test_recovery_without_a_method_is_refused(self) -> None:
        board = Board()
        self.change(recovery="manual")
        self.assert_untouched(self.operate("recover", board), board, "no automatic recovery")

    def test_chip_names_of_both_esptool_generations(self) -> None:
        names = {
            esp_output("ESP32-D0WD-V3 (revision v3.1)"): "esp32",
            "Chip type:          ESP32-S3 (QFN56) (revision v0.2)\n": "esp32s3",
            "Chip is ESP8266EX\n": "esp8266",
            "Chip type:          ESP32-C3 (revision v0.4)\n": "ESP32-C3",
            "Chip is ESP32-S2FH4\n": "ESP32-S2FH4",
            "": "",
        }
        for output, target in names.items():
            self.assertEqual(ciot_flash.chip_target(output), target)


class HttpHealthTests(FlashCase):
    def test_health_can_be_asked_over_the_network(self) -> None:
        self.assertEqual(self.operate("flash", Board(), keep=True, kind="http")["result"], "blocked")
        self.change(endpoints={"runtime": {"protocol": "http", "host": "192.0.2.1", "port": 5050, "path": "/v1/device"}})
        self.assertEqual(self.operate("flash", Board(), keep=True, kind="http")["result"], "pass")
        self.assertEqual(self.operate("recover", Board(), kind="http")["result"], "pass")
        for call in self.health.call_args_list:
            self.assertEqual(call.args[0].url, "http://192.0.2.1:5050/v1/device")
            self.assertEqual(call.args[3], f"mac-{MAC}")

    def test_another_board_at_the_address_is_not_healthy(self) -> None:
        core = SimpleNamespace(data=SimpleNamespace(ciot=SimpleNamespace(info=SimpleNamespace(ifaces=[1, 2]))))
        info = SimpleNamespace(device_id=bytes.fromhex(MAC.replace(":", "")))
        answer = SimpleNamespace(message=SimpleNamespace(data=SimpleNamespace(sys=SimpleNamespace(info=info))))
        client = SimpleNamespace(
            protocol=SimpleNamespace(IfaceType=SimpleNamespace(IFACE_TYPE_SYS=2), DataType=mock.Mock()), get_data=lambda *_: answer
        )
        ciot_flash.check_address(client, core, f"mac-{MAC}")
        with self.assertRaises(ciot_flash.Failed):
            ciot_flash.check_address(client, core, "mac-aa:bb:cc:00:00:02")


class NrfTests(FlashCase):
    target = "nrf52-pca10040"
    recovery = "jlink"
    EXTENDED = ":020000041000EA\n"

    def build(self, target: str, uicr: str = "", **configuration) -> Path:
        path = super().build(target)
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["artifacts"] = []
        for role in ("softdevice", "flash"):
            image = path.parent / f"{role}.hex"
            image.write_text(f":0400000001020304F2\n{uicr if role == 'flash' else ''}:00000001FF\n", encoding="ascii")
            manifest["artifacts"].append({"role": role, "path": str(image), "sha256": sha256(image)})
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return path

    def test_flash_uses_the_programmer_of_the_saved_port(self) -> None:
        board = Board()
        self.assertEqual(self.operate("flash", board)["result"], "pass")
        self.assertEqual(board.steps(), ["--com", "--deviceversion", "--memrd", "--program", "--program", "--reset"])
        for command in board.commands[1:]:
            self.assertEqual(command[command.index("--snr") + 1], "222")
        self.assertIn("softdevice.hex", board.commands[3][board.commands[3].index("--program") + 1])
        self.assertEqual(self.device()["hardware_id"], "nrf-89abcdefcc000001")

    def test_same_programmer_on_another_chip_is_refused(self) -> None:
        self.operate("flash", Board())
        board = Board(mac="aa:bb:cc:00:00:02")
        self.assertEqual(self.operate("erase", board)["result"], "blocked")
        self.assertNotIn("--eraseall", board.steps())

    def test_lease_covers_the_slowest_recovery(self) -> None:
        self.operate("flash", Board(), keep=True)
        limits = []
        board = Board()

        def tool(command: list[str], timeout: float) -> tuple[int, str]:
            limits.append(timeout)
            return board(command, timeout)

        with mock.patch.object(ciot_flash, "run_tool", tool):
            ciot_flash.operate("recover", "board", "me", "runtime", ESPTOOL, [])
        self.assertGreater(ciot_flash.OPERATION_SECONDS, sum(limits) + ciot_flash.NETWORK_HEALTH_SECONDS)

    def test_recover_never_removes_readback_protection(self) -> None:
        self.operate("flash", Board(), keep=True)
        board = Board()
        self.assertEqual(self.operate("recover", board)["result"], "pass")
        self.assertEqual(board.steps()[3], "--eraseall")
        self.assertFalse([command for command in board.commands if {"--recover", "--rbp"} & set(command)])

    def test_image_that_sets_readback_protection_is_refused(self) -> None:
        board = Board()
        protect = self.build(self.target, uicr=f"{self.EXTENDED}:0412080000FFFFFFE5\n")
        self.assert_untouched(self.operate("flash", board, manifest_path=protect), board, "readback protection")
        reset_pin = self.build(self.target, uicr=f"{self.EXTENDED}:0812000015000000150000 00BC\n".replace(" ", ""))
        self.assertEqual(self.operate("flash", board, manifest_path=reset_pin)["result"], "pass")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class HealthTests(unittest.TestCase):
    def wait(self, answers, faults: tuple = (), logs: dict | None = None, lost: dict | None = None) -> ciot_flash.Run:
        """Ask a fake Core. `answers(now)` tells whether it replies at that time.

        `logs` and `lost` map a time to the text that comes with the next answer or with the loss of the port.
        """
        clock = Clock()
        self.clock = clock

        def due(texts: dict | None) -> str:
            times = [at for at in texts or {} if at <= clock.now]
            return "".join(texts.pop(at) for at in times)

        class Client:
            def __init__(self, *_: object) -> None:
                pass

            def __enter__(self) -> None:
                pass

            def __exit__(self, *_: object) -> None:
                pass

            def get_data(self, *_: object) -> Response:
                if not answers(clock.now):
                    clock.now += 2
                    raise RequestTimeout("silent")
                if text := due(lost):
                    error = TransportError("port lost")
                    error.logs = text
                    raise error
                return Response("info", 0, "ERR_OK", due(logs))

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        run = mock.Mock()
        run.recorder = Recorder(Path(folder.name) / "output.log", Redactor())
        self.addCleanup(run.recorder.close)
        run.recorder.faults += faults
        protocol = SimpleNamespace(IfaceType=mock.Mock(), DataType=mock.Mock())
        with (
            mock.patch.object(ciot_flash, "CiotClient", Client),
            mock.patch.object(ciot_flash.time, "monotonic", clock.monotonic),
            mock.patch.object(ciot_flash.time, "sleep", clock.sleep),
        ):
            ciot_flash.wait_for_core(SimpleNamespace(kind="uart"), protocol, run)
        return run

    def test_steady_core_is_healthy(self) -> None:
        self.wait(lambda now: now > 3).add_message.assert_called_once_with("info")

    def test_silent_hanging_or_crashing_firmware_is_not(self) -> None:
        for answers in (lambda now: False, lambda now: now < 3, lambda now: now % 6 < 3):
            with self.assertRaises(ciot_flash.Failed):
                self.wait(answers)
        with self.assertRaises(ciot_flash.Failed):
            self.wait(lambda now: True, faults=({"kind": "panic", "excerpt": [], "pending": 0},))

    def test_restart_while_waiting_starts_the_wait_again(self) -> None:
        self.wait(lambda now: True, logs={4: "rst:0x1 (POWERON)\n"})
        self.assertGreaterEqual(self.clock.now, 4 + ciot_flash.STABLE_SECONDS)

    def test_crash_before_the_port_is_lost_is_seen(self) -> None:
        with self.assertRaisesRegex(ciot_flash.Failed, "crashed"):
            self.wait(lambda now: True, lost={2: "Guru Meditation Error\n"})
        self.wait(lambda now: True, lost={2: "bye\n"})


if __name__ == "__main__":
    unittest.main()
