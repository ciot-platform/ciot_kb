import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ciot_build  # noqa: E402
import ciot_lab  # noqa: E402

HOST = ciot_lab.host_target()
CMAKE = "\n".join((
    "cmake_minimum_required(VERSION 3.10...3.25)",
    "project(sample C)",
    "enable_testing()",
    "add_executable(sample main.c)",
    "add_test(NAME sample COMMAND sample)",
))
MAIN = """#include <stdio.h>
#include "examples/common/wifi_settings.local.h"
int main(void) { printf("3 Tests %d Failures 1 Ignored\\n", FAILURES); return FAILURES; }
"""


def host_tools():
    return {
        "cmake": ciot_lab.tool(ciot_lab.first_path("cmake")),
        "c_compiler": ciot_lab.tool(ciot_lab.first_path("gcc", "cc", "clang")),
        "make": ciot_lab.tool(ciot_lab.first_path("make", "mingw32-make")),
        "ninja": ciot_lab.tool(ciot_lab.first_path("ninja")),
    }


class BuildTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.source = self.root / "ciot_c"
        self.write("include/ciot.h", "#define CIOT_VER 1,2,3,4\n")
        subprocess.run(["git", "init", "-q", str(self.source)], check=True)
        environment = mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(self.root / "state" / "state.json")})
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, name: str, text: str) -> Path:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def repository(self):
        return {"path": str(self.source), "branch": "develop", "commit": "abc", "dirty": False}

    def build(self, target, tools, project=None, sdkconfig=None, repository=None):
        project = project or ciot_build.DEFAULT_PROJECTS[target]
        return ciot_build.build(target, project, sdkconfig, tools, repository or self.repository)


class HostBuildTests(BuildTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tools = host_tools()
        if not all(self.tools[name]["path"] for name in ("cmake", "c_compiler", "make")):
            self.skipTest("CMake, Make, or a C compiler is not installed")
        self.write("CMakeLists.txt", CMAKE)
        self.write("main.c", MAIN)

    def settings(self, failures="0", extra=""):
        self.write(str(ciot_build.WIFI_SETTINGS), f'#define FAILURES {failures}\n#define PASSWORD "hunter22"{extra}\n')

    def test_pass_describes_source_program_and_tests(self) -> None:
        self.settings()
        manifest = self.build(HOST, self.tools)
        self.assertEqual((manifest["result"], manifest["reasons"]), ("pass", []))
        self.assertEqual(manifest["source"]["version"], "1.2.3.4")
        self.assertEqual(manifest["tests"], {"total": 3, "failed": 0, "ignored": 1})
        self.assertTrue(manifest["configuration"]["wifi_settings_file"])
        program = Path(manifest["artifacts"][0]["path"])
        self.assertEqual(program.stem, "sample")
        self.assertEqual(manifest["artifacts"][0]["sha256"], ciot_build.sha256(program))
        self.assertEqual(json.loads(Path(manifest["manifest"]).read_text(encoding="utf-8")), manifest)

    def test_compile_error_fails_without_exposing_local_settings(self) -> None:
        self.settings(extra=" int x = ;\nint y = PASSWORD")
        manifest = self.build(HOST, self.tools)
        self.assertEqual((manifest["result"], manifest["artifacts"]), ("fail", []))
        log = Path(manifest["log"]).read_text(encoding="utf-8")
        self.assertIn("wifi_settings.local.h", log)
        self.assertNotIn("hunter22", log + json.dumps(manifest))

    def test_failing_host_tests_fail_and_keep_the_count(self) -> None:
        self.settings(failures="2")
        manifest = self.build(HOST, self.tools)
        self.assertEqual(manifest["result"], "fail")
        self.assertIn("host tests", manifest["reasons"][0])
        self.assertEqual(manifest["tests"]["failed"], 2)

    def test_source_change_during_the_build_fails(self) -> None:
        self.settings()
        states = iter([self.repository(), {**self.repository(), "dirty": True}])
        manifest = self.build(HOST, self.tools, repository=lambda: next(states))
        self.assertEqual(manifest["result"], "fail")
        self.assertIn("changed during the build", manifest["reasons"][0])

    def test_host_builds_do_not_see_the_idf(self) -> None:
        self.settings()
        self.write("CMakeLists.txt", CMAKE + "\nif(DEFINED ENV{IDF_PATH})\n  message(FATAL_ERROR idf)\nendif()\n")
        with mock.patch.dict(os.environ, {"IDF_PATH": "somewhere"}):
            self.assertEqual(self.build(HOST, self.tools)["result"], "pass")


class FirmwareBuildTests(BuildTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.config = self.write("examples/esp32/sdkconfig", 'CONFIG_IDF_TARGET="esp32"\nCONFIG_SOC_X=y\nCONFIG_KEEP=y\n')
        idf = {"path": str(self.root / "idf"), "version": "5.4.3", "python": "", "activation_script": ""}
        self.tools = {"esp_idf": [idf]}
        self.commands = []

    def fake_idf(self, chip, files=("bootloader.bin", "app.bin", "app.elf"), generated="", edit=None):
        def run(builder, _step, command, cwd=None):
            if edit:
                self.write(edit, "changed while building")
            self.commands.append((command, dict(builder.environment)))
            builder.build.mkdir()
            for name in files:
                (builder.build / name).write_bytes(name.encode())
            flasher = {
                "flash_files": {"0x10000": "app.bin", "0x1000": "bootloader.bin"},
                "flash_settings": {"flash_size": "4MB"},
                "extra_esptool_args": {"chip": chip} if chip else {},
            }
            (builder.build / "flasher_args.json").write_text(json.dumps(flasher), encoding="utf-8")
            (builder.build / "project_description.json").write_text('{"app_elf": "app.elf"}', encoding="utf-8")
            with (builder.output / "sdkconfig").open("a", encoding="utf-8") as stream:
                stream.write(generated)
            return ""

        return mock.patch.object(ciot_build.Builder, "run", run)

    def test_esp32_lists_images_by_offset_and_drops_msystem(self) -> None:
        with mock.patch.dict(os.environ, {"MSYSTEM": "MINGW32"}), self.fake_idf("esp32"):
            manifest = self.build("esp32", self.tools)
        self.assertEqual(manifest["result"], "pass")
        self.assertEqual([item.get("offset") for item in manifest["artifacts"]], ["0x1000", "0x10000", None])
        self.assertFalse(manifest["configuration"]["derived_for_target"])
        self.assertNotIn("MSYSTEM", self.commands[0][1])
        self.assertNotIn(str(self.config), " ".join(self.commands[0][0]))

    def test_another_edit_of_a_dirty_checkout_fails_the_build(self) -> None:
        self.write(".gitignore", "sdkconfig\nignored\n")
        dirty = {**self.repository(), "dirty": True}
        for name, result in (("src/new.c", "fail"), ("examples/esp32/sdkconfig", "fail"), ("ignored", "pass")):
            with self.subTest(name), self.fake_idf("esp32", edit=name):
                self.config.write_text('CONFIG_IDF_TARGET="esp32"\n', encoding="utf-8")
                manifest = self.build("esp32", self.tools, repository=lambda: dirty)
                self.assertEqual(manifest["result"], result)

    def test_similar_configuration_names_do_not_share_a_folder(self) -> None:
        names = {ciot_build.output_name("esp32", "examples/esp32", name) for name in ("sdkconfig.eth", "sdkconfig-eth", None)}
        self.assertEqual(len(names), 3)

    def test_other_chip_starts_from_the_project_settings_only(self) -> None:
        with self.fake_idf("esp32s3"):
            manifest = self.build("esp32s3", self.tools)
        self.assertEqual(manifest["result"], "pass")
        self.assertTrue(manifest["configuration"]["derived_for_target"])
        defaults = Path(manifest["log"]).with_name("sdkconfig.defaults")
        self.assertEqual(defaults.read_text(encoding="utf-8"), "CONFIG_KEEP=y\n")

    def test_every_build_gets_its_own_id(self) -> None:
        with self.fake_idf("esp32"):
            ids = [self.build("esp32", self.tools)["build_id"] for _ in range(2)]
        self.assertRegex(ids[0], r"^abc-[0-9a-f]{8}$")
        self.assertNotEqual(*ids)

    def test_options_that_change_efuses_are_named(self) -> None:
        generated = "# CONFIG_SECURE_BOOT is not set\nCONFIG_SECURE_BOOT_V2_RSA_SUPPORTED=y\n"
        with self.fake_idf("esp32", generated=generated):
            self.assertEqual(self.build("esp32", self.tools)["configuration"]["irreversible"], [])
        generated = "CONFIG_SECURE_BOOT=y\nCONFIG_SECURE_FLASH_ENC_ENABLED=y\n"
        with self.fake_idf("esp32", generated=generated):
            manifest = self.build("esp32", self.tools)
        self.assertEqual(manifest["configuration"]["irreversible"], ["SECURE_BOOT", "SECURE_FLASH_ENC_ENABLED"])

    def test_project_defaults_win_over_a_generated_sdkconfig(self) -> None:
        self.write("examples/testbench/esp32/sdkconfig.defaults", "CONFIG_KEEP=y\n")
        self.write("examples/testbench/esp32/sdkconfig", 'CONFIG_IDF_TARGET="esp32s3"\nCONFIG_STALE=y\n')
        with self.fake_idf("esp32"):
            manifest = self.build("esp32", self.tools, project="examples/testbench/esp32")
        self.assertEqual(manifest["result"], "pass")
        self.assertEqual(manifest["configuration"]["sdkconfig"], "examples/testbench/esp32/sdkconfig.defaults")
        self.assertFalse(manifest["configuration"]["derived_for_target"])
        defaults = Path(manifest["log"]).with_name("sdkconfig.defaults")
        self.assertEqual(defaults.read_text(encoding="utf-8"), "CONFIG_KEEP=y\n")
        self.assertIn(f"-DSDKCONFIG_DEFAULTS={defaults.as_posix()}", self.commands[0][0])

    def test_success_without_the_expected_image_is_a_failure(self) -> None:
        with self.fake_idf("esp32", files=("bootloader.bin",)):
            missing = self.build("esp32", self.tools)
        with self.fake_idf("esp32"):
            wrong_chip = self.build("esp32s3", self.tools)
        with mock.patch.object(ciot_build.Builder, "run", return_value=""):
            nothing = self.build("esp32", self.tools)
        self.assertEqual([item["result"] for item in (missing, wrong_chip, nothing)], ["fail"] * 3)
        self.assertIn("app.bin", missing["reasons"][0])

    def test_old_output_is_removed_and_configurations_are_separate(self) -> None:
        self.write("examples/esp32/sdkconfig.eth", 'CONFIG_IDF_TARGET="esp32"\n')
        with self.fake_idf("esp32"):
            first = self.build("esp32", self.tools)
            other = self.build("esp32", self.tools, sdkconfig="examples/esp32/sdkconfig.eth")
        self.assertNotEqual(first["manifest"], other["manifest"])
        with mock.patch.object(ciot_build.Builder, "run", side_effect=ciot_build.BuildFailed("no")):
            self.build("esp32", self.tools)
        self.assertFalse(Path(first["artifacts"][0]["path"]).exists())
        self.assertTrue(Path(other["artifacts"][0]["path"]).exists())

    def test_unusable_environment_or_tool_is_blocked(self) -> None:
        self.tools["esp_idf"][0]["activation_script"] = str(self.root / "missing.sh")
        self.assertEqual(self.build("esp32", self.tools)["result"], "blocked")
        self.tools["esp_idf"][0].update(activation_script="", python=str(self.root / "missing"))
        self.assertEqual(self.build("esp32", self.tools)["result"], "blocked")

    def test_activation_that_hangs_ends_with_the_deadline(self) -> None:
        script = self.write("activate.ps1" if os.name == "nt" else "activate.sh", "sleep 60\n")
        self.tools["esp_idf"][0]["activation_script"] = str(script)
        started = time.monotonic()
        manifest = ciot_build.build(
            "esp32", ciot_build.DEFAULT_PROJECTS["esp32"], None, self.tools, self.repository, 2.0
        )
        self.assertEqual(manifest["result"], "blocked")
        self.assertIn("time that was left", manifest["reasons"][0])
        self.assertLess(time.monotonic() - started, 30)

    def test_paths_outside_the_checkout_are_refused(self) -> None:
        (self.root / "elsewhere").mkdir()
        for project in ("../elsewhere", str(self.root / "elsewhere"), "examples/none"):
            with self.assertRaises(ValueError):
                self.build("esp32", self.tools, project=project)

    def test_esp8266_images_have_offsets_and_an_id(self) -> None:
        names = ("esp8266_rtos_sdk", "esp8266_python", "xtensa_lx106_gcc", "cmake", "ninja", "make")
        tools = {name: {"path": str(self.root / name / "tool"), "version": "3.30.2"} for name in names}
        for text, separate in (('CONFIG_IDF_TARGET="esp8266"\n', False), ("CONFIG_KEEP=y\n", True)):
            self.write("examples/esp8266/sdkconfig", text)
            with self.subTest(text), mock.patch.dict(os.environ, {"MSYSTEM": "MINGW32"}), self.fake_idf(None):
                manifest = self.build("esp8266", tools)
            command, environment = self.commands[-1]
            self.assertEqual((manifest["result"], manifest["reasons"]), ("pass", []))
            self.assertEqual([item.get("offset") for item in manifest["artifacts"]], ["0x1000", "0x10000", None])
            self.assertIn(f"-DCIOT_BUILD_ID={manifest['build_id']}", command)
            self.assertEqual(any(item.startswith("-DSDKCONFIG_DEFAULTS=") for item in command), separate)
            self.assertFalse([item for item in command if item.startswith("-D") and "\\" in item])
            self.assertEqual(environment["IDF_PATH"], tools["esp8266_rtos_sdk"]["path"])
            self.assertTrue(environment["PATH"].startswith(str(self.root / "esp8266_python")))
            self.assertNotIn("MSYSTEM", environment)

    def test_nrf_uses_the_sdk_and_a_relative_output_folder(self) -> None:
        sdk = self.root / "nordic" / "nRF5_SDK_17"
        (sdk / ciot_build.SOFTDEVICE).parent.mkdir(parents=True)
        (sdk / ciot_build.SOFTDEVICE).touch()
        self.write("examples/nrf/pca10040/armgcc/Makefile", "EXAMPLE_DIR ?= ../..\nAPP_DIR ?= $(EXAMPLE_DIR)\n")
        self.write("examples/testbench/nrf/pca10040/armgcc/Makefile", "EXAMPLE_DIR := ../../../../nrf\nAPP_DIR := ../../..\n")
        tools = {
            "make": {"path": "make", "version": "4"},
            "gnu_arm": {"path": "/arm/bin/arm-none-eabi-gcc", "version": "10.3.1"},
            "nrf5_sdk_17": {"path": str(sdk), "version": ""},
        }

        def run(builder, _step, command, cwd=None):
            self.commands.append((command, cwd))
            builder.build.mkdir()
            (builder.build / "pca10040.hex").touch()
            (builder.build / "pca10040.out").touch()

        examples = self.source / "examples"
        for project, application in (("examples/nrf", "nrf"), ("examples/testbench/nrf", "testbench")):
            with self.subTest(project), mock.patch.object(ciot_build.Builder, "run", run):
                manifest = self.build("nrf52-pca10040", tools, project=project)
            command, cwd = self.commands[-1]
            self.assertEqual([item["role"] for item in manifest["artifacts"]], ["softdevice", "flash", "elf"])
            self.assertIn(f"NRF_PATH={sdk.parent.as_posix()}", command)
            # The make rules of the SDK do not work with a drive letter in the output path.
            self.assertIn("OUTPUT_DIRECTORY=build", command)
            self.assertIn(f"EXAMPLE_DIR={(examples / 'nrf').as_posix()}", command)
            self.assertIn(f"APP_DIR={(examples / application).as_posix()}", command)
            makefile = (self.source / project / "pca10040" / "armgcc" / "Makefile").as_posix()
            self.assertEqual((cwd / "Makefile").read_text(encoding="utf-8"), f"include {makefile}\n")
        self.assertEqual(self.build("nrf52840-pca10059", tools)["result"], "blocked")
        dongle = "examples/testbench/nrf/pca10059"
        self.write(f"{dongle}/armgcc/Makefile", "EXAMPLE_DIR := ../../../../nrf\nAPP_DIR := ../../..\nBOARD_DIR ?= ..\n")

        def run_dongle(builder, step, command, cwd=None):
            run(builder, step, command, cwd)
            for path in list(builder.build.iterdir()):
                path.rename(path.with_stem("pca10059"))

        with mock.patch.object(ciot_build.Builder, "run", run_dongle):
            manifest = self.build("nrf52840-pca10059", tools)
        self.assertEqual([item["role"] for item in manifest["artifacts"]], ["flash", "elf"])
        self.assertIn(f"BOARD_DIR={(self.source / dongle).as_posix()}", self.commands[-1][0])
        self.write("examples/nrf/pca10040/armgcc/Makefile", "all:\n")
        self.assertEqual(self.build("nrf52-pca10040", tools)["result"], "blocked")


class BuildCommandTests(unittest.TestCase):
    def test_missing_toolchain_is_blocked_before_anything_is_written(self) -> None:
        context_tools = {"esp_idf": []}
        arguments = ["ciot_lab.py", "build", "--target", "esp32"]
        with mock.patch.object(ciot_lab, "find_tools", return_value=context_tools), mock.patch.object(
            ciot_lab, "find_repo", return_value={"path": "somewhere"}
        ), mock.patch.object(ciot_lab, "build", side_effect=AssertionError), mock.patch.object(
            sys, "argv", arguments
        ), mock.patch("builtins.print") as printed:
            self.assertEqual(ciot_lab.main(), 5)
        self.assertEqual(json.loads(printed.call_args.args[0])["result"], "blocked")


if __name__ == "__main__":
    unittest.main()
