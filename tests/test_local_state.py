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


if __name__ == "__main__":
    unittest.main()
