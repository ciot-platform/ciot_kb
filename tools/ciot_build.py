"""Build ciot_c targets into their own directories and describe the result in a manifest."""
from __future__ import annotations

import hashlib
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
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import local_state as lab  # noqa: E402
from ciot_client import redact_text  # noqa: E402

DEFAULT_PROJECTS = {
    "windows": ".",
    "linux": ".",
    "wsl": ".",
    "esp32": "examples/esp32",
    "esp32s3": "examples/esp32",
    "esp8266": "examples/esp8266",
    "nrf52-pca10040": "examples/nrf",
    # examples/nrf has no project for the dongle.
    "nrf52840-pca10059": "examples/testbench/nrf",
}
WIFI_SETTINGS = Path("examples") / "common" / "wifi_settings.local.h"
SOFTDEVICE = Path("components") / "softdevice" / "s132" / "hex" / "s132_nrf52_7.2.0_softdevice.hex"
# Values that belong to the chip of the source configuration, not to the project.
CHIP_CONFIG = re.compile(r"CONFIG_(IDF_TARGET|IDF_FIRMWARE|SOC_)")
MAX_NAME = 40
# Options whose firmware writes eFuses by itself.
IRREVERSIBLE_CONFIG = re.compile(
    r"^CONFIG_(SECURE_BOOT|SECURE_BOOT_V[12]_ENABLED|SECURE_FLASH_ENC_ENABLED|SECURE_DISABLE_ROM_DL_MODE"
    r"|SECURE_ENABLE_SECURE_ROM_DL_MODE|BOOTLOADER_APP_ANTI_ROLLBACK|NVS_SEC_KEY_PROTECT_USING_HMAC)=y\s*$",
    re.MULTILINE,
)


class BuildFailed(Exception):
    """The toolchain ran and the build or its tests failed."""


class BuildBlocked(Exception):
    """The toolchain could not be started, so nothing is known about the source."""


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def artifact(path: Path, role: str, **details: Any) -> dict[str, Any]:
    if not path.is_file():
        raise BuildFailed(f"the build reported success but did not produce {path.name}")
    return {"role": role, "path": str(path), "size": path.stat().st_size, "sha256": sha256(path), **details}


def kill_tree(process: subprocess.Popen[str]) -> None:
    """End a build tool together with the compilers it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, check=False)
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def output_name(target: str, project: str, sdkconfig: str | None) -> str:
    """Name the build directory so that different inputs never share one."""
    parts = [target]
    if project != DEFAULT_PROJECTS[target]:
        parts.append(project)
    if sdkconfig:
        parts.append(sdkconfig)
    name = "-".join(re.sub(r"[^a-z0-9]+", "-", part.lower()).strip("-") for part in parts)
    if len(parts) > 1:
        # Different inputs can give the same name. A long one breaks ESP-IDF builds on Windows, which limits paths.
        name = f"{name[:MAX_NAME].strip('-')}-{hashlib.sha256(chr(0).join(parts).encode()).hexdigest()[:8]}"
    return name


def inside(root: Path, relative: str, label: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.exists():
        raise ValueError(f"{label} {relative} was not found in {root}")
    return path


def firmware_version(source: Path) -> str:
    text = (source / "include" / "ciot.h").read_text(encoding="utf-8", errors="replace")
    match = re.search(r"^#define\s+CIOT_VER\s+([\d,\s]+?)\s*$", text, re.MULTILINE)
    return ".".join(part.strip() for part in match.group(1).split(",")) if match else ""


def inputs_sha256(source: Path, configurations: list[Path]) -> str:
    """Identify the content of the checkout: a commit and a dirty flag do not tell two dirty trees apart."""
    # Git can ignore the settings files.
    digest = hashlib.sha256()
    for path in (source / WIFI_SETTINGS, *configurations):
        digest.update(f"{sha256(path) if path.is_file() else ''}\0".encode())
    hash_checkout(source, digest)
    return digest.hexdigest()


def hash_checkout(root: Path, digest: Any) -> None:
    """Hash the commit and the files that differ from it. Reading every file takes too long."""
    outputs = []
    for command in (["rev-parse", "--verify", "-q", "HEAD"], ["status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"]):
        try:
            result = subprocess.run(
                ["git", "--no-optional-locks", "-C", str(root), *command],
                stdin=subprocess.DEVNULL, capture_output=True, check=False,
            )
        except OSError as error:
            raise BuildBlocked(f"git could not describe the source: {error}") from error
        outputs.append(result.stdout)
    if result.returncode:
        raise BuildBlocked("git could not list the changed source files")
    digest.update(outputs[0])
    for entry in outputs[1].split(b"\0"):
        path = root / os.fsdecode(entry[3:])
        if not entry:
            continue
        digest.update(entry + b"\0")
        if path.is_file():
            digest.update(sha256(path).encode())
        elif (path / ".git").exists():
            hash_checkout(path, digest)


def local_secrets(source: Path) -> list[str]:
    """Return the values of the untracked settings: compilers quote source lines in errors."""
    try:
        text = (source / WIFI_SETTINGS).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return sorted(set(re.findall(r'"([^"\n]+)"', text)), key=len, reverse=True)


class Builder:
    def __init__(
        self, target: str, source: Path, project: Path, sdkconfig: Path | None, output: Path, tools: dict[str, Any],
        build_id: str, seconds: float | None = None,
    ):
        self.deadline = time.monotonic() + seconds if seconds else None
        self.target = target
        self.build_id = build_id
        self.source = source
        self.project = project
        self.sdkconfig = sdkconfig
        self.output = output
        self.build = output / "build"
        self.tools = tools
        self.log = output / "build.log"
        self.secrets = local_secrets(source)
        self.environment = dict(os.environ)
        self.toolchain: dict[str, Any] = {}
        self.configuration: dict[str, Any] = {"wifi_settings_file": (source / WIFI_SETTINGS).is_file()}
        self.tests: dict[str, int] | None = None

    def clean(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "<redacted>")
        return redact_text(text)

    def run(self, step: str, command: list[str], cwd: Path | None = None) -> str:
        """Run one step, append its redacted output to the log, and return that output."""
        lines: list[str] = []
        expired = threading.Event()
        with self.log.open("a", encoding="utf-8") as log:
            log.write(self.clean(f"$ {subprocess.list2cmdline(command)}\n"))
            try:
                process = subprocess.Popen(
                    command, cwd=cwd, env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                    start_new_session=os.name != "nt",
                )
            except OSError as error:
                raise BuildBlocked(f"{step} could not start: {error}") from error
            timer = None
            if self.deadline is not None:
                def expire() -> None:
                    expired.set()
                    kill_tree(process)

                timer = threading.Timer(max(0.0, self.deadline - time.monotonic()), expire)
                timer.start()
            try:
                with process:
                    for line in process.stdout or []:
                        lines.append(self.clean(line))
                        log.write(lines[-1])
            except BaseException:
                kill_tree(process)
                raise
            finally:
                if timer:
                    timer.cancel()
        if expired.is_set():
            raise BuildBlocked(f"{step} did not finish in the time that was left")
        if process.returncode:
            raise BuildFailed(f"{step} failed with exit code {process.returncode}")
        return "".join(lines)

    def execute(self) -> list[dict[str, Any]]:
        if self.target in lab.HOST_TARGETS:
            return self.host()
        if self.target == "esp8266":
            return self.esp8266()
        return self.nrf() if self.target.startswith("nrf") else self.esp_idf()

    def host(self) -> list[dict[str, Any]]:
        tools = self.tools
        # With IDF_PATH set, the ciot_c examples configure themselves as ESP-IDF projects.
        self.environment.pop("IDF_PATH", None)
        self.toolchain = {name: tools[name] for name in ("cmake", "c_compiler", "make", "ninja") if tools[name]["path"]}
        self.configuration["build_type"] = "Debug"
        if tools["make"]["path"]:
            generator, program = "MinGW Makefiles" if self.target == "windows" else "Unix Makefiles", tools["make"]["path"]
        else:
            generator, program = "Ninja", tools["ninja"]["path"]
        cmake = tools["cmake"]["path"]
        self.run("configure", [
            cmake, "-S", str(self.project), "-B", str(self.build), "-G", generator, "-DCMAKE_BUILD_TYPE=Debug",
            f"-DCMAKE_MAKE_PROGRAM={program}", f"-DCMAKE_C_COMPILER={tools['c_compiler']['path']}",
            f"-DCIOT_BUILD_ID={self.build_id}",
        ])
        self.run("build", [cmake, "--build", str(self.build), "--parallel", str(os.cpu_count() or 1)])
        programs = [artifact(path, "program") for path in sorted(self.build.rglob("*")) if is_program(path)]
        if not programs:
            raise BuildFailed("the build reported success but did not produce a program")
        self.host_tests(Path(cmake).with_name("ctest" + Path(cmake).suffix))
        return programs

    def host_tests(self, ctest: Path) -> None:
        whole_project = self.project == self.source
        command = [str(ctest), "--test-dir", str(self.build), "--verbose", "--timeout", "300"]
        failure = None
        try:
            output = self.run("host tests", [*command, f"--no-tests={'error' if whole_project else 'ignore'}"])
        except BuildFailed as error:
            failure, output = error, self.log.read_text(encoding="utf-8")
        summaries = re.findall(r"(\d+) Tests (\d+) Failures (\d+) Ignored", output)
        if summaries:
            total, failed, ignored = (sum(int(row[index]) for row in summaries) for index in range(3))
            self.tests = {"total": total, "failed": failed, "ignored": ignored}
        if failure:
            raise failure

    def load_idf(self, idf: dict[str, Any]) -> None:
        # With MSYSTEM set, idf.py prints a warning, builds nothing, and still exits with 0.
        self.environment.pop("MSYSTEM", None)
        self.environment["IDF_PATH"] = idf["path"]
        script = idf["activation_script"]
        if not script:
            return
        if script.endswith(".ps1"):
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, "-e"]
        else:
            command = ["bash", script, "-e"]
        try:
            process = subprocess.Popen(
                command, env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, start_new_session=os.name != "nt",
            )
        except OSError as error:
            raise BuildBlocked(f"the ESP-IDF environment could not be loaded: {error}") from error
        with process:
            try:
                left = None if self.deadline is None else max(0.0, self.deadline - time.monotonic())
                output = process.communicate(timeout=left)[0]
            except subprocess.TimeoutExpired:
                kill_tree(process)
                raise BuildBlocked("the ESP-IDF environment did not load in the time that was left") from None
            except BaseException:
                kill_tree(process)
                raise
        values = dict(line.split("=", 1) for line in output.splitlines() if re.match(r"[A-Z_]+=", line))
        if process.returncode or not values.get("PATH"):
            raise BuildBlocked(f"the ESP-IDF environment could not be loaded from {script}")
        values.pop("SYSTEM_PATH", None)
        values["PATH"] = values["PATH"] + os.pathsep + self.environment.get("PATH", "")
        self.environment.update(values)

    def original_sdkconfig(self) -> Path:
        """Prefer the defaults of a project that has them: its sdkconfig is a generated local file."""
        defaults = self.project / "sdkconfig.defaults"
        return self.sdkconfig or (defaults if defaults.is_file() else self.project / "sdkconfig")

    def copy_sdkconfig(self, chip_specific: bool) -> Path:
        """Copy the configuration, because the build tools rewrite the file they are given."""
        original = self.original_sdkconfig()
        text = original.read_text(encoding="utf-8")
        self.configuration["sdkconfig"] = original.relative_to(self.source).as_posix()
        self.configuration["sdkconfig_sha256"] = sha256(original)
        if not chip_specific:
            text = "".join(line for line in text.splitlines(keepends=True) if not CHIP_CONFIG.match(line))
        copy = self.output / ("sdkconfig" if chip_specific else "sdkconfig.defaults")
        copy.write_text(text, encoding="utf-8")
        return copy

    def note_irreversible_options(self) -> None:
        """Read the configuration after the build, which is when it is complete."""
        text = (self.output / "sdkconfig").read_text(encoding="utf-8")
        self.configuration["irreversible"] = sorted(set(IRREVERSIBLE_CONFIG.findall(text)))

    def idf_project(self, python: str, sdk: Path) -> list[dict[str, Any]]:
        """Build with the idf.py of ESP-IDF or of the ESP8266 SDK, which describe the image in the same way."""
        lines = self.original_sdkconfig().read_text(encoding="utf-8").splitlines()
        same_chip = f'CONFIG_IDF_TARGET="{self.target}"' in lines
        self.configuration["derived_for_target"] = not same_chip and any(CHIP_CONFIG.match(line) for line in lines)
        copy = self.copy_sdkconfig(same_chip)
        # The ESP8266 SDK takes a backslash in a path for an escape character.
        options = [
            f"-DSDKCONFIG={(self.output / 'sdkconfig').as_posix()}", f"-DIDF_TARGET={self.target}",
            f"-DCIOT_BUILD_ID={self.build_id}",
        ]
        if not same_chip:
            options.append(f"-DSDKCONFIG_DEFAULTS={copy.as_posix()}")
            if self.target == "esp8266":
                # This SDK refuses the path of a configuration that does not exist yet.
                (self.output / "sdkconfig").touch()
        self.run("build", [
            python, str(sdk / "tools" / "idf.py"),
            "-C", self.project.as_posix(), "-B", self.build.as_posix(), *options, "build",
        ])
        try:
            flasher = json.loads((self.build / "flasher_args.json").read_text(encoding="utf-8"))
            description = json.loads((self.build / "project_description.json").read_text(encoding="utf-8"))
        except OSError as error:
            raise BuildFailed("the build reported success but did not describe an image") from error
        # The ESP8266 SDK supports one chip and does not name it.
        chip = flasher["extra_esptool_args"].get("chip", "esp8266")
        if chip != self.target:
            raise BuildFailed(f"the build produced an image for {chip}")
        self.configuration["flash_settings"] = flasher["flash_settings"]
        self.note_irreversible_options()
        images = sorted(flasher["flash_files"].items(), key=lambda item: int(item[0], 16))
        return [
            *(artifact(self.build / name, "flash", offset=offset) for offset, name in images),
            artifact(self.build / description["app_elf"], "elf"),
        ]

    def esp_idf(self) -> list[dict[str, Any]]:
        idf = self.tools["esp_idf"][0]
        self.toolchain = {"esp_idf": {"path": idf["path"], "version": idf["version"]}}
        self.load_idf(idf)
        return self.idf_project(idf["python"] or sys.executable, Path(idf["path"]))

    def esp8266(self) -> list[dict[str, Any]]:
        """Use CMake: the makefiles of this SDK need MSYS2 on Windows, and do not tell the flash offsets."""
        tools = self.tools
        self.toolchain = {"esp8266_rtos_sdk": tools["esp8266_rtos_sdk"], "gcc": tools["xtensa_lx106_gcc"], "cmake": tools["cmake"]}
        self.environment.pop("MSYSTEM", None)
        # The SDK looks for every tool on the PATH, also for the Python that runs its scripts.
        names = ("esp8266_python", "xtensa_lx106_gcc", "cmake", "ninja", "make")
        folders = [str(Path(tools[name]["path"]).parent) for name in names if tools[name]["path"]]
        self.environment.update(
            IDF_PATH=tools["esp8266_rtos_sdk"]["path"], PATH=os.pathsep.join([*folders, self.environment.get("PATH", "")])
        )
        return self.idf_project(tools["esp8266_python"]["path"], Path(tools["esp8266_rtos_sdk"]["path"]))

    def nrf(self) -> list[dict[str, Any]]:
        sdk = Path(self.tools["nrf5_sdk_17"]["path"])
        gcc = self.tools["gnu_arm"]
        self.toolchain = {"gnu_arm": gcc, "nrf5_sdk_17": self.tools["nrf5_sdk_17"]}
        board = self.target.rpartition("-")[2]
        folder = self.project / board / "armgcc"
        # The SDK makes variables and rules out of the output path, and a drive letter breaks them. So the build runs in
        # the output folder with a relative path, and the folders that the makefile names relative to itself are given.
        # Also not make -C, whose messages end up in the SDK's object list.
        folders = makefile_folders(folder / "Makefile")
        (self.output / "Makefile").write_text(f"include {(folder / 'Makefile').as_posix()}\n", encoding="utf-8")
        self.run("build", [
            self.tools["make"]["path"], f"-j{os.cpu_count() or 1}", f"CIOT_PATH={self.source.parent.as_posix()}",
            f"NRF_PATH={sdk.parent.as_posix()}", f"GNU_INSTALL_ROOT={Path(gcc['path']).parent.as_posix()}/",
            f"GNU_VERSION={gcc['version']}", "GNU_PREFIX=arm-none-eabi", f"OUTPUT_DIRECTORY={self.build.name}",
            f"CIOT_BUILD_ID={self.build_id}", *(f"{name}={path.as_posix()}" for name, path in folders.items()),
        ], cwd=self.output)
        images = [artifact(self.build / f"{board}.hex", "flash"), artifact(self.build / f"{board}.out", "elf")]
        # The dongle gets only an application: its USB bootloader stays, with the SoftDevice that is already there.
        return images if board == "pca10059" else [artifact(sdk / SOFTDEVICE, "softdevice"), *images]


def makefile_folders(makefile: Path) -> dict[str, Path]:
    """Return the folders that an nRF makefile of ciot_c names relative to itself."""
    if not makefile.is_file():
        raise BuildBlocked(f"{makefile} was not found; the build needs a newer ciot_c")
    text = makefile.read_text(encoding="utf-8")
    values: dict[str, str] = {}
    for name in ("EXAMPLE_DIR", "APP_DIR", "BOARD_DIR"):
        match = re.search(rf"^{name}\s*[:?]?=\s*(\S+)", text, re.MULTILINE)
        if not match:
            if name == "BOARD_DIR":
                continue
            raise BuildBlocked(f"{makefile} does not define {name}; the build needs a newer ciot_c")
        values[name] = match.group(1).replace("$(EXAMPLE_DIR)", values.get("EXAMPLE_DIR", ""))
    return {name: (makefile.parent / value).resolve() for name, value in values.items()}


def is_program(path: Path) -> bool:
    if "CMakeFiles" in path.parts or not path.is_file():
        return False
    if os.name == "nt":
        return path.suffix.lower() == ".exe"
    if not os.access(path, os.X_OK) or ".so" in path.suffixes:
        return False
    with path.open("rb") as stream:
        return stream.read(4) == b"\x7fELF"


def build(
    target: str, project: str, sdkconfig: str | None, tools: dict[str, Any], repository: Callable[[], dict[str, Any]],
    seconds: float | None = None,
) -> dict[str, Any]:
    """Build from an empty directory and return the manifest, which is also saved next to the log."""
    before = repository()
    source = Path(before["path"])
    project_path = inside(source, project, "Project")
    config_path = inside(source, sdkconfig, "Configuration") if sdkconfig else None
    output = lab.state_path().parent / "builds" / output_name(target, project, sdkconfig)
    with lab.state_lock(output):
        if output.exists():
            shutil.rmtree(output)
        output.mkdir(parents=True)
        # The random part tells apart builds of one commit, which can differ in configuration or local changes.
        build_id = f"{before['commit'][:8]}-{secrets.token_hex(4)}"
        builder = Builder(target, source, project_path, config_path, output, tools, build_id, seconds)
        configurations = [config_path or project_path / "sdkconfig"]
        started = time.time()
        result, reasons, artifacts, inputs = "pass", [], [], ""
        try:
            inputs = inputs_sha256(source, configurations)
            artifacts = builder.execute()
            if repository() != before or inputs_sha256(source, configurations) != inputs:
                raise BuildFailed("the ciot_c checkout changed during the build, so the image has no known source")
        except BuildFailed as error:
            result, reasons = "fail", [str(error)]
        except BuildBlocked as error:
            result, reasons = "blocked", [str(error)]
        manifest = {
            "schema": 1,
            "result": result,
            "reasons": [builder.clean(reason) for reason in reasons],
            "target": target,
            "project": project,
            "build_id": build_id,
            "source": {**before, "version": firmware_version(source), "inputs_sha256": inputs},
            "configuration": builder.configuration,
            "toolchain": builder.toolchain,
            "artifacts": artifacts,
            "tests": builder.tests,
            "started_at": int(started),
            "duration_seconds": round(time.time() - started, 1),
            "log": str(builder.log),
            "manifest": str(output / "manifest.json"),
        }
        (output / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest
