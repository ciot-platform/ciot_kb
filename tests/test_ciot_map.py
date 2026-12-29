import unittest

from tools.ciot_client import frame, redact


class CiotMapTests(unittest.TestCase):
    def test_framing_uses_little_endian_payload_size(self) -> None:
        self.assertEqual(frame(b"abc"), b"{\x03\x00abc}")

    def test_redaction_is_recursive_and_case_insensitive(self) -> None:
        value = {
            "password": "secret",
            "nested": {"ApiToken": "token", "port": 5050},
            "items": [{"credential": "value", "route": "/v1/device"}],
        }
        result = redact("", value)
        self.assertEqual(result["password"], "<redacted>")
        self.assertEqual(result["nested"]["ApiToken"], "<redacted>")
        self.assertEqual(result["nested"]["port"], 5050)
        self.assertEqual(result["items"][0]["route"], "/v1/device")


if __name__ == "__main__":
    unittest.main()
