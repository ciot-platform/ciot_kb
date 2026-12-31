import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_links as tool  # noqa: E402
import validate_kb  # noqa: E402

BASE = "https://github.com/ciot-platform/ciot_c"


class LinkTests(unittest.TestCase):
    def test_branch_and_file_must_exist(self) -> None:
        asked = []

        def paths(repository: str, ref: str):
            asked.append((repository, ref))
            return {"", "src", "src/a.c"} if ref != "v1.2.3.4" else None

        with tempfile.TemporaryDirectory() as folder:
            page = Path(folder) / "page.md"
            page.write_text(
                f"[a]({BASE}/blob/develop/src/a.c#L4) [b]({BASE}/tree/develop/src/) <{BASE}/blob/develop/gone.c>\n"
                f"[c]({BASE}/blob/feat-x/src/a.c) [d]({BASE}/blob/v1.2.3.4/src/a.c) [e]({BASE}/issues/1) {BASE}/tree/main",
                encoding="utf-8",
            )
            count, errors = tool.check([page], paths)
        self.assertEqual(count, 6)
        self.assertEqual([error.rpartition(": ")[2] for error in errors], [
            "the file does not exist", "feat-x is not a maintained branch, a commit, or a version", "v1.2.3.4 does not exist",
        ])
        self.assertEqual(asked, [("ciot-platform/ciot_c", ref) for ref in ("develop", "v1.2.3.4", "main")])


class CredentialTests(unittest.TestCase):
    def test_values_are_found_and_placeholders_are_not(self) -> None:
        for text in ('"password": "hunter22"', "API_KEY = 'abcd1234'", "mqtt_password: `letmein`"):
            self.assertTrue(validate_kb.CREDENTIAL.search(text), text)
        for text in ('"password": "${wifi.password}"', 'password = "<value>"', "`password` is a field", '"password": ""'):
            self.assertFalse(validate_kb.CREDENTIAL.search(text), text)


if __name__ == "__main__":
    unittest.main()
