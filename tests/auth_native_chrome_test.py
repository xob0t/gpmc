import io
import unittest
from unittest.mock import patch

from gpmc.auth.native_chrome import (
    NativeChromeError,
    find_oauth_cookie,
    obtain_oauth_token_native_chrome,
)


class _Process:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


class _Socket:
    def __init__(self):
        self.closed = False

    def send_json(self, value):
        self.sent = value

    def receive_json(self):
        return {
            "id": self.sent["id"],
            "result": {
                "cookies": [
                    {
                        "name": "oauth_token",
                        "domain": ".accounts.google.com",
                        "value": "native-cookie",
                    }
                ]
            },
        }

    def close(self):
        self.closed = True


class NativeChromeTest(unittest.TestCase):
    def test_finds_only_google_oauth_cookie(self):
        cookies = [
            {"name": "oauth_token", "value": "wrong", "domain": "example.com"},
            {
                "name": "oauth_token",
                "value": "correct",
                "domain": ".accounts.google.com",
            },
        ]
        self.assertEqual(find_oauth_cookie(cookies), "correct")

    def test_launches_installed_chrome_and_reads_cookie(self):
        process = _Process()
        websocket = _Socket()
        popen_args = {}

        def popen(command, **kwargs):
            popen_args["command"] = command
            popen_args["kwargs"] = kwargs
            return process

        output = io.StringIO()
        with (
            patch(
                "gpmc.auth.native_chrome.find_chrome_executable",
                return_value="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ),
            patch("gpmc.auth.native_chrome._free_local_port", return_value=32123),
            patch("gpmc.auth.native_chrome.subprocess.Popen", side_effect=popen),
            patch(
                "gpmc.auth.native_chrome._devtools_target",
                return_value="ws://127.0.0.1:32123/devtools/page/test",
            ),
            patch("gpmc.auth.native_chrome._WebSocket", return_value=websocket),
        ):
            token = obtain_oauth_token_native_chrome(timeout=1, status=output)

        self.assertEqual(token, "native-cookie")
        self.assertTrue(process.terminated)
        self.assertTrue(websocket.closed)
        self.assertIn("--remote-debugging-port=32123", popen_args["command"])
        self.assertIn("OAuth cookie received", output.getvalue())
        self.assertNotIn(token, output.getvalue())

    def test_rejects_non_positive_timeout(self):
        with self.assertRaisesRegex(NativeChromeError, "greater than zero"):
            obtain_oauth_token_native_chrome(timeout=0)


if __name__ == "__main__":
    unittest.main()
