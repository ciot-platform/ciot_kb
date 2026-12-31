"""Run host programs and monitor boards for a bounded time, and keep the evidence of each run."""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_state as lab  # noqa: E402
from ciot_build import sha256  # noqa: E402
from ciot_client import CiotClient, Redactor, TransportError, UartTransport  # noqa: E402

MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_LINE_BYTES = 8192
MAX_FAULTS = 10
MAX_HISTORY = 5000
LINES_BEFORE, LINES_AFTER = 10, 20
BOOT_LOOP = 3
INCOMPLETE_LINE = "<incomplete line omitted>\n"
LONG_LINE = "<long line omitted>\n"
STOP_SIGNAL = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
# The break goes to a whole process group, so the program needs its own.
PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

FAULTS = {
    "panic": re.compile(
        r"Guru Meditation Error|abort\(\) was called|assert failed:|Assertion .*failed|CORRUPT HEAP"
        r"|stack smashing|A stack overflow in task|HARD FAULT|ASSERTION FAILED|Fatal error",
        re.IGNORECASE,
    ),
    "sanitizer": re.compile(r"ERROR: \w+Sanitizer|runtime error:"),
    "watchdog": re.compile(
        r"watchdog got triggered|Interrupt wdt timeout|rst:0x\w+ \((?!\w*BROWN)\w*WDT\w*\)|rst cause:\s*4|wdt reset",
        re.IGNORECASE,
    ),
    "brownout": re.compile(r"Brownout detector was triggered|rst:0x\w+ \(\w*BROWN\w*\)", re.IGNORECASE),
}
# Printed once per start by the boot ROM of every ESP chip.
BOOT = re.compile(r"rst:0x[0-9a-f]+ \(|rst cause:\s*\d", re.IGNORECASE)


class Recorder:
    """Writes a redacted log line by line and looks for faults in the original text."""

    def __init__(self, path: Path, redactor: Redactor, expected: Iterable[str] = ()) -> None:
        self.redactor = redactor
        self.missing = {text: re.compile(text) for text in expected}
        self.faults: list[dict[str, Any]] = []
        self.boots = 0
        # Starts that the caller asked for do not count as a boot loop.
        self.requested_boots = 0
        self.starts: deque[dict[str, Any]] = deque(maxlen=BOOT_LOOP)
        self.lines = 0
        self.history: deque[tuple[int, str]] = deque(maxlen=MAX_HISTORY)
        self.truncated = False
        self._file = path.open("w", encoding="utf-8", newline="\n")
        self._size = 0
        self._partial = b""
        self._long = False
        self._recent: deque[str] = deque(maxlen=LINES_BEFORE)
        self._last = ""

    def feed(self, data: bytes) -> None:
        *lines, self._partial = (self._partial + data).split(b"\n")
        for line in lines:
            if self._long:
                self._long = False
                self._inspect(line.decode("utf-8", errors="replace"), LONG_LINE)
            else:
                self._line(line + b"\n")
        if len(self._partial) > MAX_LINE_BYTES:
            # A secret can be cut by the limit, so the whole line is inspected but not written.
            if not self._long:
                self.lines += 1
                self._write(LONG_LINE)
            self._long = True
            self._inspect(self._partial.decode("utf-8", errors="replace"), LONG_LINE)
            self._partial = b""

    def boundary(self) -> int:
        """Return the number of the last line that can hold text received so far, also when it is unfinished."""
        return self.lines + bool(self._partial and not self._long)

    def booted_after(self, line: int) -> bool:
        return any(start["line"] > line for start in self.starts)

    def forget_faults(self) -> int:
        """Drop the faults and starts seen so far, because other firmware caused them. Return how many faults there were."""
        found = len(self.faults) + (self.boots - self.requested_boots >= BOOT_LOOP)
        self.faults.clear()
        self.starts.clear()
        self.boots = self.requested_boots = 0
        return found

    def close(self) -> None:
        if self._partial and not self._long:
            # It can end inside a secret that is only recognized as a whole.
            self._inspect(self._partial.decode("utf-8", errors="replace"), INCOMPLETE_LINE)
            self._write(INCOMPLETE_LINE)
            self._partial = b""
        self._file.close()

    def _line(self, raw: bytes) -> None:
        self.lines += 1
        safe = self.redactor.lines(raw.replace(b"\r", b""))
        self._inspect(raw.decode("utf-8", errors="replace"), safe)
        self.history.append((self.lines, safe.rstrip("\n")))
        self._write(safe)

    def _inspect(self, text: str, safe: str) -> None:
        for fault in self.faults:
            if fault["pending"]:
                fault["excerpt"].append(safe.rstrip("\n"))
                fault["pending"] -= 1
        if boots := len(BOOT.findall(text)):
            self.boots += boots
            self.starts.append({"kind": "boot", "line": self.lines, "excerpt": [*self._recent, safe.rstrip("\n")]})
        self.missing = {name: pattern for name, pattern in self.missing.items() if not pattern.search(text)}
        for name, pattern in FAULTS.items():
            if pattern.search(text) and len(self.faults) < MAX_FAULTS:
                excerpt = [*self._recent, safe.rstrip("\n")]
                self.faults.append({"kind": name, "line": self.lines, "excerpt": excerpt, "pending": LINES_AFTER})
        self._recent.append(safe.rstrip("\n"))

    def _write(self, safe: str) -> None:
        # Consecutive binary lines give the same placeholder; one is enough.
        if safe == self._last and safe.startswith("<binary"):
            return
        self._last = safe
        self._size += len(safe.encode("utf-8"))
        if self._size > MAX_LOG_BYTES:
            self.truncated = True
            return
        self._file.write(safe)
        self._file.flush()


class Run:
    """One bundle: summary.json, output.log, messages.jsonl, and the build manifest when there is one."""

    def __init__(self, kind: str, name: str, redactor: Redactor, expected: Iterable[str], details: dict[str, Any]) -> None:
        self.started = datetime.now(timezone.utc)
        # The name of a refused run is what the caller typed.
        safe_name = re.sub(r"[^\w.-]+", "-", name)[:64]
        folder = f"{self.started:%Y%m%dT%H%M%SZ}-{kind}-{safe_name}-{secrets.token_hex(3)}"
        self.path = lab.state_path().parent / "runs" / folder
        self.path.mkdir(parents=True)
        self.kind = kind
        self.redactor = redactor
        self.details = details
        self.recorder = Recorder(self.path / "output.log", redactor, expected)
        self.messages = 0
        self._clock = time.monotonic()

    def add_message(self, message: Any) -> None:
        self.messages += 1
        entry = {"at": datetime.now(timezone.utc).isoformat(), "message": self.redactor.message(message)}
        with (self.path / "messages.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")

    def finish(self, failed: list[str], blocked: list[str]) -> dict[str, Any]:
        recorder = self.recorder
        recorder.close()
        failed = list(failed)
        for fault in recorder.faults:
            fault.pop("pending")
            failed.append(f"{fault['kind']} reported at log line {fault['line']}")
        if recorder.boots - recorder.requested_boots >= BOOT_LOOP:
            failed.append(f"boot loop: {recorder.boots} starts in {round(time.monotonic() - self._clock)} s")
            recorder.faults.extend(recorder.starts)
        if not blocked:
            failed += [f"expected output was not seen: {text}" for text in recorder.missing]
        # A fault that was seen stays a failure, even if the run could not be completed.
        result = "fail" if failed else "blocked" if blocked else "pass"
        summary = {
            "schema": 1,
            "kind": self.kind,
            "result": result,
            "reasons": [self.redactor.text(reason) for reason in failed + blocked],
            "started_at": self.started.isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "duration_seconds": round(time.monotonic() - self._clock, 1),
            "faults": recorder.faults,
            "boots": recorder.boots,
            "log_lines": recorder.lines,
            "log_truncated": recorder.truncated,
            "messages": self.messages,
            "bundle": str(self.path),
            **self.details,
        }
        (self.path / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return summary


def refused(kind: str, name: str, reason: str, known: Iterable[str] = ()) -> dict[str, Any]:
    """Keep the evidence of a run that was not allowed to start."""
    redactor = Redactor()
    for value in known:
        redactor.learn_value(value)
    return Run(kind, name, redactor, [], {"name": name}).finish([], [reason])


def find_program(manifest_path: Path, target: str, name: str) -> tuple[dict[str, Any], Path]:
    """Return the manifest and the program, only if the file is still the one that was built."""
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"no build was found at {manifest_path}; run the build command first") from None
    if manifest.get("result") != "pass" or manifest.get("target") != target:
        raise ValueError(f"{manifest_path} is not a passed build for {target}")
    programs = {Path(item["path"]).stem: item for item in manifest["artifacts"] if item["role"] == "program"}
    if name not in programs:
        raise ValueError(f"the build has no program {name} (available: {', '.join(sorted(programs))})")
    path = Path(programs[name]["path"])
    if not path.is_file() or sha256(path) != programs[name]["sha256"]:
        raise ValueError(f"{path} is missing or is not the file described by the manifest")
    return manifest, path


def contain(process: subprocess.Popen[bytes]) -> Callable[[], None]:
    """Return a function that ends the process and everything it started, even after it exited."""
    if os.name != "nt":
        # The process leads its own group, which exists for as long as one member does.
        def kill_group() -> None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        return kill_group

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not kernel.AssignProcessToJobObject(job, int(process._handle)) and process.poll() is None:  # type: ignore[attr-defined]
        error = ctypes.WinError(ctypes.get_last_error())
        process.kill()
        raise error

    def kill_job() -> None:
        kernel.TerminateJobObject(job, 1)
        kernel.CloseHandle(job)

    return kill_job


class HostProgram:
    """One process in its own folder, whose output goes to the recorder of a run."""

    def __init__(self, run: Run, program: Path) -> None:
        work = run.path / "work"
        work.mkdir()
        # Without a terminal, the C library holds back output that is lost when the program is stopped.
        buffering = [stdbuf, "-oL", "-eL"] if (stdbuf := shutil.which("stdbuf")) and os.name != "nt" else []
        self.process = subprocess.Popen(
            [*buffering, str(program)],
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=PROCESS_GROUP,
            start_new_session=os.name != "nt",
        )
        self._kill_all = contain(self.process)
        self._recorder = run.recorder
        self._lock = threading.Lock()
        self._stopped = False
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        while data := self.process.stdout.read1(65536):  # type: ignore[attr-defined]
            with self._lock:
                if self._stopped:
                    return
                self._recorder.feed(data)

    def stop(self) -> None:
        """End the program and its children, and wait until all of their output is recorded."""
        if self.process.poll() is None:
            try:
                # On Windows, a console break lets the C runtime write out what it still holds; terminate() does not.
                if os.name == "nt":
                    self.process.send_signal(STOP_SIGNAL)
                else:
                    os.killpg(self.process.pid, STOP_SIGNAL)
            except OSError:
                self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        self._kill_all()
        self.process.wait()
        # On Linux, a child that made its own session escapes and can keep the pipe open.
        self._reader.join(timeout=10)
        with self._lock:
            self._stopped = True


def run_program(
    target: str, name: str, manifest_path: Path, seconds: float, expected: list[str], known: Iterable[str]
) -> dict[str, Any]:
    try:
        manifest, program = find_program(manifest_path, target, name)
    except ValueError as error:
        return refused("run", name, str(error), known)
    redactor = Redactor()
    for value in known:
        redactor.learn_value(value)
    details = {"target": target, "program": str(program), "source": manifest["source"], "exit_code": None}
    run = Run("run", name, redactor, expected, details)
    shutil.copyfile(manifest_path, run.path / "build.json")
    failed: list[str] = []
    blocked: list[str] = []
    try:
        host = HostProgram(run, program)
    except OSError as error:
        return run.finish(failed, [f"the program could not start: {error}"])
    try:
        details["exit_code"] = host.process.wait(timeout=seconds)
        if host.process.returncode:
            failed.append(f"the program ended with exit code {host.process.returncode}")
    except subprocess.TimeoutExpired:
        pass
    except KeyboardInterrupt:
        blocked.append("the run was interrupted")
    finally:
        host.stop()
    details["stopped_after_timeout"] = details["exit_code"] is None and not blocked
    return run.finish(failed, blocked)


def monitor_device(
    device_id: str, owner: str | None, profile: str, seconds: float, expected: list[str], known: Iterable[str], protocol: Any
) -> dict[str, Any]:
    state = lab.load_state(lab.state_path())
    device = state["devices"].get(device_id, {})
    serial = device.get("profiles", {}).get(profile, {}).get("serial", {})
    port = serial.get("port")
    if refusal := lab.device_refusal(state, device_id, "monitor", owner, port, []):
        return refused("monitor", device_id, refusal[1], known)
    if not port:
        return refused("monitor", device_id, f"device {device_id} has no saved serial profile {profile}", known)
    details = {
        "device": {
            "id": device_id,
            "target": device["target"],
            "board": device["board"],
            "usb_instance_ids": device["usb_instance_ids"],
        },
        "serial": {"profile": profile, "port": port, "baud": serial["baud"]},
    }
    client = CiotClient(UartTransport(port, serial["baud"]), protocol)
    for value in known:
        client.redactor.learn_value(value)
    run = Run("monitor", device_id, client.redactor, expected, details)
    blocked: list[str] = []
    received = False

    def collect() -> None:
        nonlocal received
        # Taken from the transport because faults are searched in the text before redaction.
        data = client.transport.take_log()
        received = received or bool(data or client.events)
        run.recorder.feed(data)
        while client.events:
            run.add_message(client.events.popleft())

    deadline = time.monotonic() + seconds
    try:
        with client:
            try:
                while (remaining := deadline - time.monotonic()) > 0:
                    client.poll(min(remaining, 0.5))
                    collect()
            finally:
                collect()
    except TransportError as error:
        blocked.append(f"the serial connection was lost: {error}" if received else str(error))
    except KeyboardInterrupt:
        blocked.append("the run was interrupted")
    if not received and not blocked:
        blocked.append("the board sent nothing, so its state is unknown")
    return run.finish([], blocked)
