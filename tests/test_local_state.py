import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "local_state.py"


class LocalStateTests(unittest.TestCase):
    def run_tool(self, state_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment["CIOT_KB_STATE_PATH"] = str(state_path)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_profile_does_not_prompt_or_fall_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_tool(Path(directory) / "state.json", "get", "--target", "esp32")
        self.assertEqual(result.returncode, 2)
        self.assertIn("No saved serial selection", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_saved_profile_is_reused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            saved = self.run_tool(
                state_path,
                "set",
                "--target",
                "esp32",
                "--port",
                "<confirmed-port>",
                "--baud",
                "115200",
            )
            loaded = self.run_tool(state_path, "get", "--target", "esp32")
        self.assertEqual(saved.returncode, 0)
        self.assertEqual(loaded.returncode, 0)
        self.assertEqual(json.loads(loaded.stdout)["serial"]["port"], "<confirmed-port>")

    def test_reconfiguration_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.run_tool(
                state_path, "set", "--target", "nrf52-pca10040", "--port", "old", "--baud", "115200"
            )
            refused = self.run_tool(
                state_path, "set", "--target", "nrf52-pca10040", "--port", "new", "--baud", "115200"
            )
            replaced = self.run_tool(
                state_path,
                "set",
                "--target",
                "nrf52-pca10040",
                "--port",
                "new",
                "--baud",
                "115200",
                "--replace",
            )
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(replaced.returncode, 0)

    def test_device_inventory_is_saved_and_listed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            saved = self.run_tool(
                state_path,
                "set-device",
                "--id",
                "bench-esp32",
                "--target",
                "esp32",
                "--board",
                "devkit",
                "--capability",
                "flash-uart",
                "--capability",
                "ota",
                "--enabled",
            )
            listed = self.run_tool(state_path, "list")
        self.assertEqual(saved.returncode, 0)
        self.assertEqual(listed.returncode, 0)
        state = json.loads(listed.stdout)
        self.assertEqual(state["version"], 2)
        self.assertEqual(state["devices"]["bench-esp32"]["target"], "esp32")
        self.assertTrue(state["devices"]["bench-esp32"]["enabled"])

    def test_device_reconfiguration_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            command = [
                "set-device",
                "--id",
                "bench-nrf",
                "--target",
                "nrf52-pca10040",
                "--board",
                "PCA10040",
            ]
            self.run_tool(state_path, *command)
            refused = self.run_tool(state_path, *command)
            replaced = self.run_tool(state_path, *command, "--replace")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(replaced.returncode, 0)

    def test_linux_discovery_lists_supported_serial_nodes(self) -> None:
        from tools.local_state import discover_linux_ports

        with tempfile.TemporaryDirectory() as directory:
            dev = Path(directory)
            usb = dev / "ttyUSB0"
            acm = dev / "ttyACM0"
            usb.touch()
            acm.touch()
            result = discover_linux_ports(dev)

        ports = {entry["port"] for entry in result}
        self.assertIn(str(usb), ports)
        self.assertIn(str(acm), ports)

    def test_linux_discovery_exposes_stable_by_id_alias(self) -> None:
        from tools.local_state import discover_linux_ports

        with tempfile.TemporaryDirectory() as directory:
            dev = Path(directory)
            port = dev / "ttyUSB0"
            alias_dir = dev / "serial" / "by-id"
            alias_dir.mkdir(parents=True)
            port.touch()
            alias = alias_dir / "usb-example-id"
            try:
                alias.symlink_to(port)
            except (NotImplementedError, OSError):
                self.skipTest("Directory symlinks are unavailable")
            result = discover_linux_ports(dev)

        entry = next(item for item in result if item["name"] == "ttyUSB0")
        self.assertEqual(entry["aliases"], str(alias))
        self.assertEqual(entry["usb_instance_id"], str(alias))

    def test_usb_identity_confidence_is_not_automatic_confirmation(self) -> None:
        from tools.local_state import classify_port

        cp210 = classify_port({"port": "TEST1", "name": "CP210", "description": "USB\\VID_10C4&PID_EA60"})
        jlink = classify_port({"port": "TEST2", "name": "J-Link", "description": "USB\\VID_1366&PID_1025"})

        self.assertEqual(cp210["confidence"], "inferred")
        self.assertEqual(cp210["requires_physical_confirmation"], "true")
        self.assertEqual(cp210["usb_instance_id"], cp210["description"])
        self.assertEqual(jlink["confidence"], "deterministic")
        self.assertEqual(jlink["requires_physical_confirmation"], "false")

    def test_linux_driver_name_is_not_a_bindable_usb_identity(self) -> None:
        from tools.local_state import device_port_matches, port_usb_identity

        port = {"port": "/dev/ttyUSB0", "description": "cp210x", "aliases": ""}
        self.assertEqual(port_usb_identity(port), "")
        self.assertFalse(device_port_matches({"usb_instance_ids": ["cp210x"]}, port))

    def test_canonical_by_id_path_matches_discovered_port(self) -> None:
        from tools.local_state import port_matches_path

        port = {
            "port": "/dev/ttyUSB0",
            "description": "cp210x",
            "aliases": "/dev/serial/by-id/usb-example-id",
        }
        self.assertTrue(port_matches_path(port, "/dev/serial/by-id/usb-example-id"))
        self.assertTrue(port_matches_path(port, "/dev/ttyUSB0"))

    def test_esptool_current_output_is_parsed(self) -> None:
        from tools.local_state import parse_esptool_chip

        output = "Detecting chip type... ESP8266\nChip type:          ESP8266EX\n"
        self.assertEqual(parse_esptool_chip(output), "ESP8266EX")

    def test_esptool_legacy_output_is_parsed(self) -> None:
        from tools.local_state import parse_esptool_chip

        self.assertEqual(parse_esptool_chip("Chip is ESP32-D0WD\n"), "ESP32-D0WD")

    def test_endpoint_is_saved_without_becoming_a_global_route(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            saved = self.run_tool(
                state_path,
                "set-endpoint",
                "--target",
                "esp32",
                "--profile",
                "test-http",
                "--protocol",
                "http",
                "--host",
                "192.0.2.1",
                "--path",
                "/v3/test",
                "--requires",
                "connected to device AP",
            )
            listed = self.run_tool(state_path, "list")
        self.assertEqual(saved.returncode, 0)
        endpoint = json.loads(listed.stdout)["endpoints"]["esp32:test-http"]
        self.assertEqual(endpoint["path"], "/v3/test")
        self.assertEqual(endpoint["requires"], "connected to device AP")

    def test_endpoint_reconfiguration_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            command = [
                "set-endpoint",
                "--target",
                "esp32",
                "--profile",
                "test-http",
                "--protocol",
                "http",
                "--host",
                "192.0.2.1",
            ]
            self.run_tool(state_path, *command)
            refused = self.run_tool(state_path, *command)
            replaced = self.run_tool(state_path, *command, "--replace")
        self.assertEqual(refused.returncode, 3)
        self.assertEqual(replaced.returncode, 0)

    def test_protocol_specific_serial_settings_are_saved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            saved = self.run_tool(
                state_path,
                "set",
                "--target",
                "windows",
                "--profile",
                "modbus",
                "--port",
                "COM50",
                "--baud",
                "115200",
                "--protocol",
                "modbus-rtu",
                "--parity",
                "none",
                "--data-bits",
                "8",
                "--stop-bits",
                "1",
                "--server-id",
                "1",
            )
            loaded = self.run_tool(state_path, "get", "--target", "windows", "--profile", "modbus")
        self.assertEqual(saved.returncode, 0)
        self.assertEqual(json.loads(loaded.stdout)["serial"]["server_id"], 1)

    def test_protected_device_is_blocked_for_ai(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.run_tool(
                state_path,
                "set-device",
                "--id",
                "gateway",
                "--target",
                "esp32",
                "--board",
                "reserved gateway",
                "--capability",
                "monitor",
                "--enabled",
            )
            protected = self.run_tool(
                state_path,
                "protect-device",
                "--id",
                "gateway",
                "--protect",
                "--reason",
                "production device",
            )
            blocked = self.run_tool(state_path, "check-device", "--id", "gateway", "--operation", "flash")
            available = self.run_tool(state_path, "list-available")
        self.assertEqual(protected.returncode, 0)
        self.assertEqual(blocked.returncode, 4)
        self.assertNotIn("gateway", json.loads(available.stdout))

    def test_unprotect_requires_explicit_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.run_tool(
                state_path, "set-device", "--id", "dongle", "--target", "nrf", "--board", "test dongle", "--enabled"
            )
            self.run_tool(state_path, "protect-device", "--id", "dongle", "--protect")
            refused = self.run_tool(state_path, "protect-device", "--id", "dongle", "--unprotect")
            allowed = self.run_tool(
                state_path, "protect-device", "--id", "dongle", "--unprotect", "--confirm"
            )
        self.assertEqual(refused.returncode, 4)
        self.assertEqual(allowed.returncode, 0)

    def test_preflight_reports_tool_availability(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_tool(Path(directory) / "state.json", "preflight")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIn("host", report)
        self.assertIn("tools", report)
        self.assertTrue({"nrfjprog", "jlink", "esptool", "idf_py"} <= report["tools"].keys())

    def test_protected_usb_identity_blocks_wrong_logical_device(self) -> None:
        from tools.local_state import protected_port_owner, device_port_matches

        state = {
            "devices": {
                "gateway": {
                    "protected": True,
                    "usb_instance_ids": [r"USB\VID_1915&PID_520F\protected-instance"],
                },
                "dongle": {
                    "protected": False,
                    "usb_instance_ids": [r"USB\VID_1915&PID_520F\dongle-instance"],
                },
                "unbound": {"protected": False},
            }
        }
        gateway_port = {
            "port": "TEST-PORT",
            "description": "USB Serial Device",
            "usb_instance_id": r"USB\VID_1915&PID_520F\protected-instance",
        }
        owner = protected_port_owner(state, gateway_port)
        self.assertIsNotNone(owner)
        self.assertEqual(owner[0], "gateway")
        self.assertFalse(device_port_matches(state["devices"]["dongle"], gateway_port))
        self.assertFalse(device_port_matches(state["devices"]["unbound"], gateway_port))

    def test_windows_esptool_script_is_launched_through_python(self) -> None:
        from tools.local_state import find_esptool

        with mock.patch("tools.local_state.command_path", side_effect=[r"C:\tools\esptool.py"]), mock.patch(
            "tools.local_state.platform.system", return_value="Windows"
        ):
            command = find_esptool()

        self.assertEqual(command, [sys.executable, r"C:\tools\esptool.py"])


if __name__ == "__main__":
    unittest.main()
