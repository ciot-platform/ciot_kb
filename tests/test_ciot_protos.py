import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ciot_protos as tool  # noqa: E402

SOURCE = """syntax = "proto3";
package Ciot;
enum LinkState { LINK_STATE_DOWN = 0; LINK_STATE_UP = 1; }
message LinkMQTTCfg { string url = 1; LinkState state = 2; oneof kind { bytes raw = 3; } }
"""
HEADER = """typedef enum { CIOT_LINK_STATE_DOWN = 0, CIOT_LINK_STATE_UP = 1 } x;
#define CIOT_LINK_MQTT_CFG_FIELDLIST(X, a) \\
X(a, STATIC,   SINGULAR, STRING,   url,               1) \\
X(a, STATIC,   SINGULAR, UENUM,    state,             2) \\
X(a, STATIC,   ONEOF,    FIXED_LENGTH_BYTES,  (kind,raw,kind.raw),   3)
#define CIOT_LINK_MQTT_CFG_CALLBACK NULL
"""


@unittest.skipUnless(importlib.util.find_spec("grpc_tools"), "grpcio-tools is not installed")
class CompareTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.protos, self.ciot_c = Path(folder.name) / "protos", Path(folder.name) / "ciot_c"
        self.write(self.protos, "ciot/proto/v2/link.proto", SOURCE)
        self.write(self.protos, "ciot/proto/v2/unused.proto", SOURCE.replace("Link", "Other").replace("LINK", "OTHER"))
        self.write(self.ciot_c, "src/protos/ciot/proto/v2/link.pb.h", HEADER)
        command = [sys.executable, "-m", "grpc_tools.protoc", f"-I{self.protos}", f"--python_out={self.ciot_c / 'scripts'}"]
        subprocess.run([*command, "ciot/proto/v2/link.proto"], check=True)

    def write(self, root: Path, name: str, text: str) -> None:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        (self.ciot_c / "scripts").mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, repository: Path) -> str:
        git = ["git", "-C", str(repository), "-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "files"], check=True)
        return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def compare(self) -> list[str]:
        return tool.compare(self.ciot_c, self.commit(self.ciot_c), self.protos, self.commit(self.protos))

    def test_equal_files_have_no_differences(self) -> None:
        self.assertEqual(self.compare(), [])

    def test_a_change_of_the_source_is_found_in_both_languages(self) -> None:
        text = SOURCE.replace("url = 1", "url = 4").replace("LINK_STATE_UP = 1", "LINK_STATE_UP = 2") + "message New {}\n"
        self.write(self.protos, "ciot/proto/v2/link.proto", text)
        self.assertEqual(self.compare(), [
            "link.pb.h: LinkMQTTCfg has other fields", "link.pb.h: New is missing", "link.pb.h: LinkState has other values",
            "link_pb2.py differs from its source",
        ])

    def test_generated_files_without_a_source_are_found(self) -> None:
        self.write(self.ciot_c, "src/protos/ciot/proto/v2/old.pb.h", HEADER)
        self.write(self.ciot_c, "src/protos/ciot/proto/v2/link.pb.h", HEADER + "#define CIOT_GONE_FIELDLIST(X, a) \\\n\n")
        self.assertEqual(self.compare(), ["old.pb.h has no source", "link.pb.h: CIOT_GONE is not in the source"])

    def test_sources_that_cannot_be_used_are_no_result(self) -> None:
        self.write(self.protos, "ciot/proto/v2/link.proto", "nonsense")
        with self.assertRaisesRegex(tool.CompareError, "do not compile"):
            self.compare()
        with self.assertRaisesRegex(tool.CompareError, "could not be read"):
            tool.compare(self.ciot_c, "0" * 40, self.protos, "0" * 40)


if __name__ == "__main__":
    unittest.main()
