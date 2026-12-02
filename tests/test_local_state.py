import json
import os
import subprocess
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
