import contextlib
import copy
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ciot_lab  # noqa: E402
import local_state  # noqa: E402

ALL_CAPABILITIES = ["flash-uart", "monitor", "ciot-uart", "http", "mqtt", "ota"]


def found(path="/tool"):
    return {"path": path, "version": "1.0"}


class ResourceTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        protos = self.repo / "scripts" / "ciot" / "proto" / "v2"
        protos.mkdir(parents=True)
        (protos / "msg_pb2.py").touch()
        self.known_good = self.repo / "scripts" / "known-good.json"
        self.known_good.touch()
        patcher = mock.patch.object(ciot_lab, "known_good_manifest", return_value=self.known_good)
        patcher.start()
        self.addCleanup(patcher.stop)

    def context(self, **changes):
        names = (
            "cmake", "c_compiler", "make", "ninja", "esptool", "esp8266_rtos_sdk", "esp8266_python", "xtensa_lx106_gcc",
            "gnu_arm", "nrf5_sdk_17", "nrfjprog", "jlink",
        )
        tools = {name: found() for name in names}
        tools["esp_idf"] = [
            {"path": "/idf", "version": "5.4.3", "selected": True, "python": sys.executable, "compilers": ["esp32", "esp32s3"]}
        ]
        tools["python_packages"] = {"protobuf": "7", "pyserial": "3.5", "paho-mqtt": "2.1"}
        repo = {"path": str(self.repo), "branch": "develop", "commit": "abc", "dirty": False}
        values = {
            "host": "windows",
            "tools": tools,
            "repos": {"ciot_c": repo, "ciot_protos": repo},
            "ports": [self.port(1), self.port(2)],
            "reachable": {("board-1", 5050): True, ("board-2", 5050): False},
        }
        return ciot_lab.Context(**{**values, **changes})

    def port(self, number):
        return {"port": f"PORT{number}", "usb_instance_id": f"USB-{number}", "identity": "usb", "confidence": "inferred"}

    def board(self, number, **changes):
        return {
            "target": "esp32",
            "board": "devkit",
            "capabilities": list(ALL_CAPABILITIES),
            "enabled": True,
            "protected": False,
            "usb_instance_ids": [f"USB-{number}"],
            "autonomy": {"operations": sorted(local_state.GRANTABLE_OPERATIONS)},
            "safe_gpio_pins": [4],
            "recovery": "esptool-uart",
            "profiles": {"runtime": {"serial": {"port": f"PORT{number}", "baud": 115200}}},
            "endpoints": {"api": {"protocol": "http", "host": f"board-{number}", "port": 5050}},
            **changes,
        }

    def report(self, devices, context=None, **sections):
        state = {"version": 3, "profiles": {}, "devices": devices, "endpoints": {}, "leases": {}, **sections}
        return ciot_lab.resources_data(state, context or self.context())

    def blocked(self, item):
        self.assertEqual(item["status"], "blocked")
        self.assertTrue(item["reasons"])
        return " | ".join(item["reasons"])

    def test_two_boards_with_the_same_target_are_reported_apart(self) -> None:
        devices = self.report({"esp-a": self.board(1), "esp-b": self.board(2)})["devices"]
        self.assertEqual(devices["esp-a"]["connected_ports"], ["PORT1"])
        self.assertEqual(devices["esp-b"]["connected_ports"], ["PORT2"])
        self.assertEqual(devices["esp-a"]["transports"]["http"], {"status": "runnable"})
        self.assertIn("board-2:5050", self.blocked(devices["esp-b"]["transports"]["http"]))

    def test_ready_board_runs_everything_its_target_supports(self) -> None:
        operations = self.report({"esp-a": self.board(1)})["devices"]["esp-a"]["operations"]
        blocked = {name for name, item in operations.items() if item["status"] == "blocked"}
        self.assertEqual(blocked, {"dfu"})
        self.assertEqual(set(operations), local_state.READ_OPERATIONS | local_state.GRANTABLE_OPERATIONS)

    def test_recover_needs_a_known_good_image(self) -> None:
        self.known_good.unlink()
        operations = self.report({"esp-a": self.board(1)})["devices"]["esp-a"]["operations"]
        self.assertIn("known-good", self.blocked(operations["recover"]))
        self.assertEqual(operations["flash"], {"status": "runnable"})

    def test_every_blocked_entry_has_a_reason(self) -> None:
        bare = {"target": "esp32", "board": "devkit", "enabled": True}
        nrf = {"target": "nrf52-pca10040", "board": "pca10040", "enabled": True}
        empty = self.context()
        for name, value in empty.tools.items():
            empty.tools[name] = [] if name == "esp_idf" else dict.fromkeys(value, "")
        empty.repos["ciot_c"] = {"path": ""}
        report = self.report({"bare": bare, "nrf": nrf}, empty)
        entries = [item for target in report["targets"].values() for item in target.values()]
        for device in report["devices"].values():
            entries += [*device["transports"].values(), *device["operations"].values()]
        for item in entries:
            self.blocked(item)

    def test_protected_and_leased_boards_are_blocked_and_not_contacted(self) -> None:
        lease = {"owner": "other", "acquired_at": 0, "expires_at": time.time() + 60}
        context = self.context(reachable={})
        with mock.patch.object(ciot_lab.socket, "create_connection", side_effect=AssertionError):
            devices = self.report(
                {"kept": self.board(1, protected=True, protection_reason="gateway"), "busy": self.board(2)},
                context,
                leases={"busy": lease},
            )["devices"]
        self.assertIn("gateway", self.blocked(devices["kept"]["operations"]["read"]))
        self.assertIn("leased by other", self.blocked(devices["busy"]["operations"]["flash"]))

        mine = self.report({"busy": self.board(1)}, self.context(owner="other"), leases={"busy": lease})
        self.assertEqual(mine["devices"]["busy"]["operations"]["flash"], {"status": "runnable"})

    def test_missing_grant_pin_port_and_tool_are_named(self) -> None:
        context = self.context()
        context.tools["esptool"] = {"path": "", "version": ""}
        board = self.board(9, autonomy={"operations": []}, safe_gpio_pins=[])
        operations = self.report({"esp": board}, context)["devices"]["esp"]["operations"]
        flash = self.blocked(operations["flash"])
        for text in ("not granted", "esptool", "connected"):
            self.assertIn(text, flash)
        self.assertIn("declared safe", self.blocked(operations["gpio"]))

    def test_saved_port_of_another_board_is_not_accepted(self) -> None:
        board = self.board(1)
        board["profiles"]["runtime"]["serial"]["port"] = "PORT2"
        report = self.report({"esp": board})["devices"]["esp"]
        self.assertIn("PORT2", self.blocked(report["transports"]["uart"]))
        for operation in ("flash", "monitor"):
            self.assertIn("PORT2", self.blocked(report["operations"][operation]))
        board["profiles"] = {}
        report = self.report({"esp": board})["devices"]["esp"]
        for operation in ("flash", "monitor"):
            self.assertIn("no runtime serial profile", self.blocked(report["operations"][operation]))

    def test_incomplete_esp_idf_cannot_build(self) -> None:
        context = self.context()
        idf = context.tools["esp_idf"][0]
        idf["compilers"] = ["esp32"]
        targets = self.report({}, context)["targets"]
        self.assertEqual(targets["esp32"]["build"], {"status": "runnable"})
        self.assertIn("no compiler for esp32s3", self.blocked(targets["esp32s3"]["build"]))
        idf["python"] = str(self.repo / "missing")
        self.assertIn("Python environment", self.blocked(self.report({}, context)["targets"]["esp32"]["build"]))

    def test_unsupported_esp_idf_is_used_only_when_it_is_wanted(self) -> None:
        def reasons(wanted, *versions):
            context = self.context()
            idf = context.tools["esp_idf"][0]
            entries = [{**idf, "version": version, "active": active} for version, active in versions]
            context.tools.update(esp_idf=ciot_lab.order_idf(entries, wanted), esp_idf_wanted=wanted)
            return context.tools["esp_idf"][0]["version"], ciot_lab.build_reasons("esp32", context)

        self.assertEqual(reasons("", ("6.1.0", False), ("5.5.5", False)), ("5.5.5", []))
        self.assertEqual(reasons("6.1", ("5.5.5", True), ("6.1.0", False)), ("6.1.0", []))
        self.assertEqual(reasons("5.4", ("5.5.5", True), ("5.4.5", False)), ("5.4.5", []))
        version, found = reasons("", ("5.5.5", False), ("6.1.0", True))
        self.assertEqual(version, "6.1.0")
        self.assertIn("does not build with ESP-IDF 6.1.0", found[0])
        self.assertIn("5.4 (CIOT_IDF_VERSION) is not installed; found 5.5.5", reasons("5.4", ("5.5.5", True))[1][0])

    def test_esp8266_needs_its_python_and_cmake_3(self) -> None:
        context = self.context()
        self.assertEqual(ciot_lab.build_reasons("esp8266", context), [])
        context.tools["cmake"] = {"path": "/cmake", "version": "4.4.3"}
        context.tools["esp8266_python"] = {"path": "", "version": ""}
        found = " ".join(ciot_lab.build_reasons("esp8266", context))
        self.assertIn("ESP8266_PYTHON", found)
        self.assertIn("needs CMake 3", found)

    def test_targets_name_what_is_missing(self) -> None:
        context = self.context()
        context.tools["nrf5_sdk_17"] = {"path": "", "version": ""}
        targets = self.report({}, context)["targets"]
        self.assertEqual(targets["windows"]["run"], {"status": "runnable"})
        self.assertEqual(targets["esp32s3"]["build"], {"status": "runnable"})
        self.assertIn("NRF_PATH", self.blocked(targets["nrf52-pca10040"]["build"]))
        self.assertIn("this host is windows", self.blocked(targets["linux"]["build"]))

    def test_fixtures_of_this_host_and_unregistered_ports(self) -> None:
        endpoints = {
            "windows:broker": {"protocol": "mqtt", "host": "broker"},
            "linux:broker": {"protocol": "mqtt", "host": "elsewhere"},
        }
        context = self.context(reachable={("broker", 1883): True, ("board-1", 5050): True})
        report = self.report({"esp": self.board(1)}, context, endpoints=endpoints)
        self.assertEqual([item["host"] for item in report["fixtures"]["network"]], ["broker"])
        self.assertTrue(report["fixtures"]["network"][0]["reachable"])
        self.assertEqual([port["port"] for port in report["unregistered_ports"]], ["PORT2"])

    def test_reachability_uses_a_real_connection(self) -> None:
        context = self.context(reachable={})
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            self.assertTrue(context.answers("127.0.0.1", port))
        self.assertFalse(self.context(reachable={}).answers("127.0.0.1", port))

    def test_command_prints_redacted_json_and_leaves_the_state_alone(self) -> None:
        board = self.board(1, description="token: hunter22")
        board["endpoints"]["api"]["requires"] = "http://user:hunter22@proxy"
        state = {"version": 3, "profiles": {}, "devices": {"esp": board}, "endpoints": {}, "leases": {}}
        path = self.repo / "state.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        before = path.read_bytes()
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CIOT_KB_STATE_PATH": str(path)}), mock.patch.object(
            ciot_lab, "detect", lambda owner: self.context(owner=owner)
        ), mock.patch.object(sys, "argv", ["ciot_lab.py", "resources"]), contextlib.redirect_stdout(output):
            self.assertEqual(ciot_lab.main(), 0)
        self.assertIn("esp", json.loads(output.getvalue())["devices"])
        self.assertNotIn("hunter22", output.getvalue())
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([item.name for item in self.repo.iterdir() if item.is_file()], ["state.json"])


class DetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def install(self, name, version):
        path = self.root / name
        (path / "tools" / "cmake").mkdir(parents=True)
        (path / "tools" / "idf.py").touch()
        lines = zip(("MAJOR", "MINOR", "PATCH"), version.split("."))
        (path / "tools" / "cmake" / "version.cmake").write_text(
            "\n".join(f"set(IDF_VERSION_{part} {value})" for part, value in lines), encoding="utf-8"
        )
        return path

    def test_selected_installation_is_first(self) -> None:
        old, new = self.install("old", "5.4.3"), self.install("new", "5.5.4")
        file = self.root / "eim_idf.json"
        entries = [{"id": "n", "path": str(new)}, {"id": "o", "path": str(old)}, {"id": "x", "path": "gone"}]
        file.write_text(json.dumps({"idfInstalled": entries, "idfSelectedId": "o"}), encoding="utf-8")
        with mock.patch.dict(os.environ):
            os.environ.pop("IDF_PATH", None)
            found_idf = ciot_lab.find_idf([file, self.root / "absent.json"])
        self.assertEqual([item["version"] for item in found_idf], ["5.4.3", "5.5.4"])
        self.assertEqual([item["selected"] for item in found_idf], [True, False])

    def test_idf_path_alone_uses_the_rest_of_that_installation(self) -> None:
        old, new = self.install("old", "5.4.3"), self.install("new", "6.1.0")
        file = self.root / "eim_idf.json"
        entries = [
            {"id": name, "path": str(path), "python": f"{name}-python", "activationScript": f"{name}.ps1"}
            for name, path in (("new", new), ("old", old))
        ]
        file.write_text(json.dumps({"idfInstalled": entries, "idfSelectedId": "new"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"IDF_PATH": str(old)}):
            os.environ.pop("IDF_PYTHON_ENV_PATH", None)
            found_idf = ciot_lab.order_idf(ciot_lab.find_idf([file]), "")
        self.assertEqual([item["version"] for item in found_idf], ["5.4.3", "6.1.0"])
        self.assertEqual((found_idf[0]["python"], found_idf[0]["activation_script"]), ("old-python", "old.ps1"))

    def test_esp8266_sdk_is_not_taken_for_esp_idf(self) -> None:
        sdk = self.install("rtos", "3.4.0")
        (sdk / "components" / "esp8266").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"IDF_PATH": str(sdk)}):
            os.environ.pop("ESP8266_RTOS_SDK_PATH", None)
            self.assertEqual(ciot_lab.find_idf([]), [])
            self.assertEqual(ciot_lab.find_esp8266_sdk(), str(sdk))

    def test_compilers_are_found_in_both_folder_layouts(self) -> None:
        for name, parent in (("eim", self.root / "eim"), ("classic", self.root / "classic" / "tools")):
            tools = parent / "xtensa-esp-elf" / "esp-14.2.0" / "xtensa-esp-elf" / "bin"
            tools.mkdir(parents=True)
            (tools / "xtensa-esp32-elf-gcc").touch()
            (tools / "xtensa-esp32s3-elf-gcc-ar").touch()
            with mock.patch.object(local_state, "command_path", return_value=""):
                self.assertEqual(ciot_lab.idf_compilers(str(self.root / name)), ["esp32"])

    def test_python_without_esptool_is_skipped(self) -> None:
        entries = [{"python": sys.executable}, {"python": str(self.root / "gone")}, {"python": __file__}]

        def output(command: list[str]) -> str:
            return "esptool 4.8" if command[0] == __file__ else ""

        with mock.patch.object(local_state, "find_esptool", return_value=None):
            with mock.patch.object(ciot_lab, "command_output", output):
                self.assertEqual(ciot_lab.find_esptool(entries), [__file__, "-m", "esptool"])
                self.assertIsNone(ciot_lab.find_esptool(entries[:2]))

    def test_esp8266_python_must_have_the_packages_of_the_sdk(self) -> None:
        tools = self.root / "tools"
        tools.mkdir()
        # The script of the SDK also needs IDF_PATH, although it gets the file as an argument.
        script = "import os, sys\nassert os.environ['IDF_PATH'] and sys.argv[1:] == ['-r', sys.argv[2]]\n"
        with mock.patch.dict(os.environ, {"ESP8266_PYTHON": sys.executable}):
            os.environ.pop("IDF_PATH", None)
            for text, expected in ((script + "print('ok')\n", [sys.executable]), (script + "sys.exit(1)\n", None)):
                (tools / "check_python_dependencies.py").write_text(text, encoding="utf-8")
                with mock.patch.object(local_state, "command_path", return_value=""):
                    self.assertEqual(ciot_lab.find_esp8266_python(str(self.root)), expected)
            self.assertIsNone(ciot_lab.find_esp8266_python(""))

    def test_java_jlink_is_not_the_segger_tool(self) -> None:
        paths = {"JLink.exe": r"C:\Program Files\Java\bin\jlink.exe"}
        with mock.patch.object(local_state, "command_path", lambda name: paths.get(name, "")):
            self.assertEqual(ciot_lab.find_jlink()["path"], "")

    def test_failing_command_has_no_output(self) -> None:
        self.assertEqual(ciot_lab.command_output([str(self.root / "missing")]), "")
        self.assertEqual(ciot_lab.command_output([sys.executable, "-c", "raise SystemExit(3)"]), "")


if __name__ == "__main__":
    unittest.main()
