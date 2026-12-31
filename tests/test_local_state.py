import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "local_state.py"
sys.path.insert(0, str(ROOT / "tools"))

import local_state  # noqa: E402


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

    def test_reading_survives_a_replacement_by_another_process(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            state = local_state.load_state(path)
            state["devices"]["board"] = {"target": "esp32"}
            local_state.save_state(path, state)
            text = path.read_text(encoding="utf-8")
            with mock.patch.object(local_state, "SHARED_PAUSE_SECONDS", 0):
                with mock.patch.object(Path, "read_text", side_effect=[PermissionError(13, "in use"), text]) as read:
                    self.assertEqual(local_state.load_state(path), state)
                self.assertEqual(read.call_count, 2)
                with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "no access")):
                    with self.assertRaises(PermissionError):
                        local_state.load_state(path)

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
                "windows",
                "--port",
                "<confirmed-port>",
                "--baud",
                "115200",
            )
            loaded = self.run_tool(state_path, "get", "--target", "windows")
        self.assertEqual(saved.returncode, 0)
        self.assertEqual(loaded.returncode, 0)
        self.assertEqual(json.loads(loaded.stdout)["serial"]["port"], "<confirmed-port>")

    def test_reconfiguration_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-nrf", "nrf52-pca10040")
            command = ["set", "--device", "bench-nrf", "--baud", "115200", "--port"]
            self.run_tool(state_path, *command, "old")
            refused = self.run_tool(state_path, *command, "new")
            replaced = self.run_tool(state_path, *command, "new", "--replace")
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
        self.assertEqual(state["version"], 3)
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
            self.add_device(state_path, "bench-esp32", "esp32")
            saved = self.run_tool(
                state_path,
                "set-endpoint",
                "--device",
                "bench-esp32",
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
        state = json.loads(listed.stdout)
        self.assertEqual(state["endpoints"], {})
        endpoint = state["devices"]["bench-esp32"]["endpoints"]["test-http"]
        self.assertEqual(endpoint["path"], "/v3/test")
        self.assertEqual(endpoint["requires"], "connected to device AP")

    def test_endpoint_reconfiguration_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-esp32", "esp32")
            command = [
                "set-endpoint",
                "--device",
                "bench-esp32",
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

    def add_device(self, state_path: Path, device_id: str, target: str, *extra: str) -> None:
        result = self.run_tool(
            state_path, "set-device", "--id", device_id, "--target", target, "--board", "devkit", "--enabled", *extra
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def read_state(self, state_path: Path) -> dict:
        return json.loads(self.run_tool(state_path, "list").stdout)

    def check(self, state_path: Path, operation: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return self.run_tool(state_path, "check-device", "--id", "bench-a", "--operation", operation, *extra)

    def test_same_target_devices_keep_independent_profiles_and_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            for name in ("bench-a", "bench-b"):
                self.add_device(state_path, name, "esp32")
                self.run_tool(state_path, "set", "--device", name, "--port", f"port-{name}", "--baud", "115200")
                self.run_tool(
                    state_path, "set-endpoint", "--device", name, "--profile", "api", "--protocol", "http",
                    "--host", f"{name}.invalid",
                )
            devices = self.read_state(state_path)["devices"]
            refused = self.run_tool(state_path, "set", "--target", "esp32", "--port", "x", "--baud", "115200")
        for name in ("bench-a", "bench-b"):
            self.assertEqual(devices[name]["profiles"]["runtime"]["serial"]["port"], f"port-{name}")
            self.assertEqual(devices[name]["endpoints"]["api"]["host"], f"{name}.invalid")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("--device", refused.stderr)

    def test_v2_migration_assigns_only_unambiguous_entries(self) -> None:
        def serial(port: str) -> dict:
            return {"serial": {"port": port, "baud": 115200}}

        legacy = {
            "version": 2,
            "devices": {
                "bench-a": {"target": "esp32", "enabled": True, "protected": True, "usb_instance_ids": ["usb-a"]},
                "bench-b": {"target": "esp32", "enabled": True, "protected": False},
                "bench-nrf": {"target": "nrf52-pca10040", "enabled": True, "protected": False},
            },
            "profiles": {
                "esp32:runtime": serial("shared"),
                "nrf52-pca10040:runtime": serial("nrf"),
                "windows:modbus": serial("host"),
            },
            "endpoints": {"esp8266:api": {"protocol": "http", "host": "192.0.2.1"}},
        }
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state_path.write_text(json.dumps(legacy), encoding="utf-8")
            listed = self.run_tool(state_path, "list")
            missing = self.run_tool(state_path, "get", "--device", "bench-b")
            adopted = self.run_tool(
                state_path, "adopt-entry", "--device", "bench-b", "--section", "profiles", "--key", "esp32:runtime"
            )
            after = self.read_state(state_path)
        state = json.loads(listed.stdout)
        self.assertEqual(state["version"], 3)
        self.assertEqual(set(state["profiles"]), {"esp32:runtime", "windows:modbus"})
        self.assertEqual(set(state["endpoints"]), {"esp8266:api"})
        self.assertEqual(state["devices"]["bench-nrf"]["profiles"]["runtime"], serial("nrf"))
        self.assertTrue(state["devices"]["bench-a"]["protected"])
        self.assertEqual(state["devices"]["bench-a"]["usb_instance_ids"], ["usb-a"])
        self.assertIn("profiles/esp32:runtime (candidate devices: bench-a, bench-b)", listed.stderr)
        self.assertIn("endpoints/esp8266:api (candidate devices: none registered)", listed.stderr)
        self.assertNotIn("windows:modbus", listed.stderr)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("owner is unknown", missing.stderr)
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        self.assertEqual(after["devices"]["bench-b"]["profiles"]["runtime"], serial("shared"))
        self.assertEqual(set(after["profiles"]), {"windows:modbus"})

    def test_v1_state_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            state_path.write_text(json.dumps({"version": 1, "profiles": {"esp32:runtime": {}}}), encoding="utf-8")
            state = self.read_state(state_path)
        self.assertEqual(state["version"], 3)
        self.assertEqual(state["profiles"], {"esp32:runtime": {}})

    def test_operations_require_a_grant(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            grant = ["grant-autonomy", "--id", "bench-a", "--operation", "flash"]
            self.assertEqual(self.check(state_path, "monitor").returncode, 0)
            self.assertEqual(self.check(state_path, "flash").returncode, 4)
            self.assertEqual(self.run_tool(state_path, *grant).returncode, 4)
            self.assertEqual(self.check(state_path, "flash").returncode, 4)
            self.assertEqual(self.run_tool(state_path, *grant, "--confirm").returncode, 0)
            self.assertEqual(self.check(state_path, "flash").returncode, 0)
            self.assertEqual(self.check(state_path, "erase").returncode, 4)
            self.assertEqual(self.check(state_path, "flsh").returncode, 4)
            self.run_tool(state_path, "revoke-autonomy", "--id", "bench-a")
            self.assertEqual(self.check(state_path, "flash").returncode, 4)

    def test_grant_does_not_override_protected_or_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            self.run_tool(state_path, "grant-autonomy", "--id", "bench-a", "--all", "--confirm")
            self.assertEqual(self.check(state_path, "flash").returncode, 0)
            self.run_tool(state_path, "protect-device", "--id", "bench-a", "--protect")
            self.assertEqual(self.check(state_path, "flash").returncode, 4)
            lease = self.run_tool(state_path, "acquire-lease", "--id", "bench-a", "--owner", "session-a")
            self.assertEqual(lease.returncode, 4)
            self.run_tool(state_path, "protect-device", "--id", "bench-a", "--unprotect", "--confirm")
            self.run_tool(
                state_path, "set-device", "--id", "bench-a", "--target", "esp32", "--board", "devkit", "--replace"
            )
            self.assertEqual(self.check(state_path, "flash").returncode, 4)

    def test_board_that_needs_a_person_is_blocked_until_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            state = self.read_state(state_path)
            state["devices"]["bench-a"].update(needs_human={"reason": "recovery failed", "at": 1}, hardware_id="mac-1")
            state_path.write_text(json.dumps(state), encoding="utf-8")
            self.add_device(state_path, "bench-a", "esp32", "--replace")
            blocked = self.check(state_path, "read")
            clear = ["clear-needs-human", "--id", "bench-a"]
            self.assertEqual(self.run_tool(state_path, *clear).returncode, 4)
            self.assertEqual(self.check(state_path, "read").returncode, 4)
            self.assertEqual(self.run_tool(state_path, *clear, "--confirm").returncode, 0)
            self.assertEqual(self.check(state_path, "read").returncode, 0)
            self.assertEqual(self.read_state(state_path)["devices"]["bench-a"]["hardware_id"], "mac-1")
            self.add_device(state_path, "bench-a", "esp32s3", "--replace")
            self.assertNotIn("hardware_id", self.read_state(state_path)["devices"]["bench-a"])
        self.assertEqual(blocked.returncode, 4)
        self.assertIn("recovery failed", blocked.stderr)

    def test_irreversible_operations_are_always_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            self.run_tool(state_path, "grant-autonomy", "--id", "bench-a", "--all", "--confirm")
            state = self.read_state(state_path)
            for operation in ("efuse", "secure-boot", "flash-encryption", "readback-protection"):
                refused = self.run_tool(
                    state_path, "grant-autonomy", "--id", "bench-a", "--operation", operation, "--confirm"
                )
                self.assertEqual(refused.returncode, 4)
                state["devices"]["bench-a"]["autonomy"]["operations"].append(operation)
            state_path.write_text(json.dumps(state), encoding="utf-8")
            for operation in ("efuse", "secure-boot", "flash-encryption", "readback-protection"):
                self.assertEqual(self.check(state_path, operation).returncode, 4)

    def test_gpio_is_limited_to_declared_safe_pins(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32", "--safe-gpio", "4", "--safe-gpio", "5")
            self.run_tool(state_path, "grant-autonomy", "--id", "bench-a", "--operation", "gpio", "--confirm")
            self.assertEqual(self.check(state_path, "gpio", "--pin", "4", "--pin", "5").returncode, 0)
            self.assertEqual(self.check(state_path, "gpio", "--pin", "4", "--pin", "6").returncode, 4)
            self.assertEqual(self.check(state_path, "gpio").returncode, 4)

    def test_lease_excludes_other_owners_until_it_expires(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            acquire = ["acquire-lease", "--id", "bench-a", "--owner"]
            release = ["release-lease", "--id", "bench-a", "--owner"]
            self.assertEqual(self.run_tool(state_path, *acquire, "session-a").returncode, 0)
            self.assertEqual(self.run_tool(state_path, *acquire, "session-a").returncode, 0)
            self.assertEqual(self.run_tool(state_path, *acquire, "session-b").returncode, 7)
            self.assertEqual(self.run_tool(state_path, *release, "session-b").returncode, 7)
            self.assertEqual(self.check(state_path, "monitor", "--owner", "session-a").returncode, 0)
            self.assertEqual(self.check(state_path, "monitor", "--owner", "session-b").returncode, 7)
            self.assertEqual(self.check(state_path, "monitor").returncode, 7)

            state = self.read_state(state_path)
            state["leases"]["bench-a"]["expires_at"] = 1
            state_path.write_text(json.dumps(state), encoding="utf-8")
            takeover = self.run_tool(state_path, *acquire, "session-b")
            self.assertEqual(takeover.returncode, 0)
            self.assertEqual(json.loads(takeover.stdout)["expired_owner"], "session-a")
            self.assertEqual(self.run_tool(state_path, *release, "session-b").returncode, 0)
            self.assertEqual(self.read_state(state_path)["leases"], {})

    def test_concurrent_lease_requests_have_one_winner(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32")
            environment = {**os.environ, "CIOT_KB_STATE_PATH": str(state_path)}
            processes = [
                subprocess.Popen(
                    [sys.executable, str(SCRIPT), "acquire-lease", "--id", "bench-a", "--owner", f"session-{index}"],
                    env=environment,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for index in range(6)
            ]
            codes = sorted(process.wait() for process in processes)
        self.assertEqual(codes, [0, 7, 7, 7, 7, 7])

    def test_replacing_a_device_keeps_protection_and_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            self.add_device(state_path, "bench-a", "esp32", "--safe-gpio", "4", "--recovery", "esptool-uart")
            self.run_tool(state_path, "grant-autonomy", "--id", "bench-a", "--operation", "flash", "--confirm")
            self.run_tool(state_path, "protect-device", "--id", "bench-a", "--protect", "--reason", "gateway")
            state = self.read_state(state_path)
            state["devices"]["bench-a"]["usb_instance_ids"] = ["usb-a"]
            state_path.write_text(json.dumps(state), encoding="utf-8")
            self.add_device(state_path, "bench-a", "esp32", "--replace")
            same_board = self.read_state(state_path)["devices"]["bench-a"]
            self.add_device(state_path, "bench-a", "esp32s3", "--replace")
            other_board = self.read_state(state_path)["devices"]["bench-a"]
        for device in (same_board, other_board):
            self.assertTrue(device["protected"])
            self.assertEqual(device["protection_reason"], "gateway")
            self.assertEqual(device["usb_instance_ids"], ["usb-a"])
        self.assertEqual(same_board["autonomy"]["operations"], ["flash"])
        self.assertEqual(same_board["safe_gpio_pins"], [4])
        self.assertEqual(same_board["recovery"], "esptool-uart")
        self.assertEqual(other_board["autonomy"]["operations"], [])
        self.assertEqual(other_board["safe_gpio_pins"], [])

    def test_esp_probe_applies_the_checks_of_the_registered_board(self) -> None:
        from tools import local_state

        port = {"port": "TEST-PORT", "usb_instance_id": "usb-a"}
        ready = {"enabled": True, "usb_instance_ids": ["usb-a"], "autonomy": {"operations": ["reset"]}}
        lease = {"owner": "other", "expires_at": time.time() + 60}
        cases = (
            ("protected", {**ready, "protected": True}, {}, 4),
            ("disabled", {**ready, "enabled": False}, {}, 4),
            ("no reset grant", {**ready, "autonomy": {}}, {}, 4),
            ("leased by another session", ready, {"gateway": lease}, 7),
            ("allowed", ready, {"gateway": {**lease, "owner": "me"}}, 0),
            ("unregistered", {**ready, "enabled": False, "usb_instance_ids": ["usb-b"]}, {}, 0),
        )
        arguments = mock.Mock(allow_reset=True, port="TEST-PORT", baud=115200, owner="me")
        probed = mock.Mock(returncode=0, stdout="Chip is ESP32-D0WD\n", stderr="")
        for name, device, leases, expected in cases:
            state = {"devices": {"gateway": device}, "leases": leases}
            with self.subTest(name), mock.patch.object(
                local_state, "discover_ports", return_value=[port]
            ), mock.patch.object(local_state, "load_state", return_value=state), mock.patch.object(
                local_state, "find_esptool", return_value=["esptool"]
            ), mock.patch.object(local_state, "run_command", return_value=probed) as run, mock.patch(
                "sys.stderr"
            ), mock.patch("sys.stdout"):
                self.assertEqual(local_state.probe_esp(arguments), expected)
                self.assertEqual(run.called, expected == 0)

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
