import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import ciot_run  # noqa: E402
from ciot_build import sha256  # noqa: E402
from ciot_client import REDACTED, Redactor, TransportError  # noqa: E402

PANIC = b"Guru Meditation Error: Core  0 panic'ed (LoadProhibited). Exception was unhandled.\r\n"
BOOT = b"rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n"


class RunCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patcher = mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(self.root / "state.json")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_bundle(self, result: dict) -> str:
        bundle = Path(result["bundle"])
        self.assertEqual(json.loads((bundle / "summary.json").read_text(encoding="utf-8")), result)
        return (bundle / "output.log").read_text(encoding="utf-8")


class RecorderTests(RunCase):
    def record(self, *chunks: bytes, expected: tuple[str, ...] = (), known: str = "") -> tuple[ciot_run.Recorder, str]:
        redactor = Redactor()
        redactor.learn_value(known)
        path = self.root / "output.log"
        recorder = ciot_run.Recorder(path, redactor, expected)
        for chunk in chunks:
            recorder.feed(chunk)
        recorder.close()
        return recorder, path.read_text(encoding="utf-8")

    def test_faults_are_told_apart(self) -> None:
        cases = {
            PANIC: ["panic"],
            b"Task watchdog got triggered. The following tasks did not reset the watchdog in time:\n": ["watchdog"],
            b"rst:0x8 (TG1WDT_SYS_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\n": ["watchdog"],
            b"rst:0xf (RTCWDT_BROWN_OUT_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\n": ["brownout"],
            b"==1==ERROR: AddressSanitizer: heap-use-after-free\n": ["sanitizer"],
            BOOT: [],
            b"I (300) wifi: started without errors\n": [],
        }
        for line, kinds in cases.items():
            with self.subTest(line=line):
                self.assertEqual([fault["kind"] for fault in self.record(line)[0].faults], kinds)

    def test_excerpt_has_the_lines_around_the_fault(self) -> None:
        lines = b"".join(b"before %d\n" % index for index in range(30))
        after = b"".join(b"after %d\n" % index for index in range(30))
        excerpt = self.record(lines + PANIC + after)[0].faults[0]["excerpt"]
        self.assertEqual(excerpt[0], "before 20")
        self.assertEqual(excerpt[-1], "after 19")

    def test_secret_split_between_reads_is_redacted_everywhere(self) -> None:
        recorder, log = self.record(b"joined with hunt", b"er22 now\n" + PANIC + b"again hunter22", known="hunter22")
        self.assertIn(f"joined with {REDACTED} now", log)
        self.assertNotIn("hunter22", log + json.dumps(recorder.faults))
        self.assertTrue(log.endswith(ciot_run.INCOMPLETE_LINE))

    def test_long_line_is_inspected_but_not_written(self) -> None:
        text = b"x" * (ciot_run.MAX_LINE_BYTES - 2) + b"hunter22"
        recorder, log = self.record(text, b"Guru Meditation Error", b" end\nnext\n", known="hunter22")
        self.assertEqual(log, ciot_run.LONG_LINE + "next\n")
        self.assertEqual([fault["kind"] for fault in recorder.faults], ["panic"])
        self.assertNotIn("hu", json.dumps(recorder.faults))
        self.assertEqual(recorder.lines, 2)

    def test_log_is_limited_but_still_inspected(self) -> None:
        with mock.patch.object(ciot_run, "MAX_LOG_BYTES", 100):
            recorder, log = self.record(b"text\n" * 100 + PANIC)
        self.assertLessEqual(len(log), 100)
        self.assertTrue(recorder.truncated)
        self.assertEqual(len(recorder.faults), 1)


class ProgramTests(RunCase):
    def run_script(self, source: str, seconds: float = 20, expected: tuple[str, ...] = ()) -> dict:
        """Run Python in place of a built program, through the real process handling."""
        script = self.root / "script.py"
        script.write_text(source, encoding="utf-8")
        program = self.root / "demo.exe"
        program.write_bytes(b"program")
        manifest = {
            "result": "pass",
            "target": "windows",
            "source": {"commit": "abc"},
            "artifacts": [{"role": "program", "path": str(program), "sha256": sha256(program)}],
        }
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps(manifest), encoding="utf-8")
        real = ciot_run.subprocess.Popen

        def start(command, **options):
            self.process = real([sys.executable, "-u", str(script)], **options)
            return self.process

        with mock.patch.object(ciot_run.subprocess, "Popen", start):
            result = ciot_run.run_program("windows", "demo", self.manifest, seconds, list(expected), [])
        self.assertIsNotNone(self.process.poll())
        self.process.stdout.close()
        return result

    def test_finished_program_passes(self) -> None:
        result = self.run_script("print('ready')", expected=("^ready",))
        self.assertEqual((result["result"], result["exit_code"]), ("pass", 0))
        self.assertEqual(self.assert_bundle(result), "ready\n")
        self.assertTrue((Path(result["bundle"]) / "build.json").is_file())

    def test_program_that_keeps_running_is_stopped(self) -> None:
        started = time.monotonic()
        result = self.run_script("import time\nprint('ready')\ntime.sleep(60)", seconds=3, expected=("ready",))
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result["result"], "pass")
        self.assertTrue(result["stopped_after_timeout"])

    def test_children_do_not_outlive_the_run(self) -> None:
        child = "import time; print('child ready', flush=True); time.sleep(60)"
        for ending in ("time.sleep(60)", "raise SystemExit(0)"):
            with self.subTest(ending=ending):
                started = time.monotonic()
                result = self.run_script(
                    "import subprocess, sys, time\n"
                    f"subprocess.Popen([sys.executable, '-u', '-c', {child!r}])\ntime.sleep(2)\n{ending}",
                    seconds=4,
                    expected=("child ready",),
                )
                # The output pipe only closes when the child is gone too.
                self.assertLess(time.monotonic() - started, 30)
                self.assertEqual(result["result"], "pass")

    def test_exit_code_and_missing_output_fail(self) -> None:
        result = self.run_script("raise SystemExit(3)", expected=("never",))
        self.assertEqual(result["result"], "fail")
        self.assertEqual(
            result["reasons"], ["the program ended with exit code 3", "expected output was not seen: never"]
        )

    def test_changed_program_is_not_run(self) -> None:
        self.run_script("pass")
        (self.root / "demo.exe").write_bytes(b"other")
        with mock.patch.object(ciot_run.subprocess, "Popen") as start:
            result = ciot_run.run_program("windows", "demo", self.manifest, 1, [], [])
            self.assertEqual(result["result"], "blocked")
            self.assertIn("is not the file described", result["reasons"][0])
            self.assert_bundle(result)
            self.assertEqual(ciot_run.run_program("linux", "demo", self.manifest, 1, [], [])["result"], "blocked")
        start.assert_not_called()


class FakeTransport:
    def __init__(self, chunks: list, open_error: bool = False) -> None:
        self.chunks = chunks
        self.open_error = open_error
        self.closed = False

    def open(self) -> None:
        if self.open_error:
            raise TransportError("cannot open TEST")

    def take_log(self) -> bytes:
        data, self.log = self.log, b""
        return data


class FakeClient:
    """Stands in for CiotClient: each poll gives the next chunk of serial text."""

    def __init__(self, transport: FakeTransport, protocol: object) -> None:
        self.transport = transport
        self.transport.log = b""
        self.redactor = Redactor()
        self.events: list = []

    def __enter__(self) -> "FakeClient":
        self.transport.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.transport.closed = True

    def poll(self, timeout: float) -> None:
        if not self.transport.chunks:
            time.sleep(timeout)
            return
        chunk = self.transport.chunks.pop(0)
        if isinstance(chunk, Exception):
            raise chunk
        self.transport.log += chunk


class MonitorTests(RunCase):
    def monitor(self, chunks: list, expected: tuple[str, ...] = (), refusal=None, open_error: bool = False) -> dict:
        device = {
            "target": "esp32",
            "board": "devkit",
            "usb_instance_ids": ["USB-1"],
            "profiles": {"runtime": {"serial": {"port": "TEST", "baud": 115200}}},
        }
        self.transport = FakeTransport(chunks, open_error)
        with (
            mock.patch.object(ciot_run.lab, "load_state", return_value={"devices": {"board": device}}),
            mock.patch.object(ciot_run.lab, "device_refusal", return_value=refusal),
            mock.patch.object(ciot_run, "UartTransport", return_value=self.transport) as uart,
            mock.patch.object(ciot_run, "CiotClient", FakeClient),
        ):
            result = ciot_run.monitor_device(
                "board", None, "runtime", 0.3, list(expected), ["hunter22"], SimpleNamespace()
            )
        self.opened = uart.called
        return result

    def test_healthy_board_passes(self) -> None:
        result = self.monitor([BOOT, b"pass:hunter22\napp ready\n"], expected=("app ready",))
        self.assertEqual((result["result"], result["boots"]), ("pass", 1))
        self.assertNotIn("hunter22", self.assert_bundle(result))
        self.assertTrue(self.transport.closed)

    def test_panic_fails_with_its_excerpt(self) -> None:
        result = self.monitor([b"starting\n" + PANIC])
        self.assertEqual(result["result"], "fail")
        self.assertIn("starting", result["faults"][0]["excerpt"])

    def test_boot_loop_fails(self) -> None:
        result = self.monitor([BOOT] * 3)
        self.assertEqual(result["result"], "fail")
        self.assertIn("boot loop: 3 starts", result["reasons"][0])
        self.assertEqual([fault["kind"] for fault in result["faults"]], ["boot"] * 3)
        self.assertIn("POWERON_RESET", result["faults"][0]["excerpt"][0])

    def test_lost_connection_keeps_a_fault_that_was_seen(self) -> None:
        self.assertEqual(self.monitor([b"text\n", TransportError("gone")])["result"], "blocked")
        self.assertTrue(self.transport.closed)
        self.assertEqual(self.monitor([PANIC, TransportError("gone")])["result"], "fail")

    def test_silent_or_unavailable_board_is_blocked(self) -> None:
        self.assertEqual(self.monitor([])["result"], "blocked")
        self.assertEqual(self.monitor([], open_error=True)["reasons"], ["cannot open TEST"])

    def test_refused_device_is_not_opened(self) -> None:
        result = self.monitor([PANIC], refusal=(4, "BLOCKED: protected."))
        self.assertEqual((result["result"], result["reasons"]), ("blocked", ["BLOCKED: protected."]))
        self.assert_bundle(result)
        self.assertFalse(self.opened)


if __name__ == "__main__":
    unittest.main()
