import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gpmc.auth import CredentialStore, CredentialStoreError
from gpmc.auth.cli import main
from gpmc.auth.credentials import ParsedCredential
from gpmc.cli import main as root_main


def auth_data(email="person@example.com"):
    from urllib.parse import urlencode

    return urlencode(
        {
            "androidId": "0123456789abcdef",
            "client_sig": "client",
            "callerSig": "caller",
            "device_country": "us",
            "Email": email,
            "google_play_services_version": "240913000",
            "lang": "en_US",
            "oauth2_foreground": "1",
            "sdk_version": "33",
            "service": "oauth2:photos.native",
            "Token": "master-token",
        }
    )


class AuthCliTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = CredentialStore(home=Path(self.temporary.name))
        self.store_patch = patch("gpmc.auth.cli.CredentialStore", return_value=self.store)
        self.store_patch.start()
        self.verify_patch = patch(
            "gpmc.auth.cli.verify_auth_data",
            side_effect=lambda value, **kwargs: __import__(
                "gpmc.auth.credentials", fromlist=["parse_credential"]
            ).parse_credential(value),
        )
        self.verify_patch.start()

    def tearDown(self):
        self.verify_patch.stop()
        self.store_patch.stop()
        self.temporary.cleanup()

    def test_upload_resolves_account_before_constructing_client(self):
        value = auth_data("upload@example.com")
        resolved = ParsedCredential(value, "upload@example.com", "en_US")
        stdin = io.StringIO()
        stdin.isatty = lambda: False
        with (
            patch("gpmc.cli.resolve_auth_data", return_value=resolved) as resolver,
            patch("gpmc.cli.Client") as client_type,
            patch.object(sys, "stdin", stdin),
            patch.object(sys, "stdout", io.StringIO()),
        ):
            client_type.return_value.upload.return_value = {}
            self.assertIsNone(root_main(["media.jpg", "--account", "upload@example.com"]))

        resolver.assert_called_once_with(
            auth_data="",
            auth_file="",
            account="upload@example.com",
            interactive=False,
        )
        self.assertEqual(client_type.call_args.kwargs["auth_data"], value)

    def test_upload_resolves_auth_file(self):
        value = auth_data("file@example.com")
        resolved = ParsedCredential(value, "file@example.com", "en_US")
        stdin = io.StringIO()
        stdin.isatty = lambda: True
        with (
            patch("gpmc.cli.resolve_auth_data", return_value=resolved) as resolver,
            patch("gpmc.cli.Client") as client_type,
            patch.object(sys, "stdin", stdin),
            patch.object(sys, "stdout", io.StringIO()),
        ):
            client_type.return_value.upload.return_value = {}
            root_main(["media.jpg", "--auth-file", "auth.txt"])
        resolver.assert_called_once_with(
            auth_data="", auth_file="auth.txt", account="", interactive=True
        )

    def test_root_cli_dispatches_auth_command(self):
        with patch("gpmc.auth.cli.main", return_value=17) as auth_main:
            self.assertEqual(root_main(["auth", "list"]), 17)
        auth_main.assert_called_once_with(["list"])

    def test_data_accepts_direct_value_without_printing_it(self):
        value = auth_data()
        output = io.StringIO()
        with patch.object(sys, "stdout", output):
            self.assertEqual(main(["data", value]), 0)
        self.assertIn("person@example.com", output.getvalue())
        self.assertNotIn("master-token", output.getvalue())
        self.assertEqual(self.store.get("person@example.com").credential.auth_data, value)

    def test_data_accepts_file(self):
        path = Path(self.temporary.name) / "auth.txt"
        path.write_text(auth_data("file@example.com"), encoding="utf-8")
        self.assertEqual(main(["data", "--file", str(path)]), 0)
        self.assertEqual(self.store.get("file@example.com").email, "file@example.com")

    def test_data_accepts_explicit_stdin(self):
        with patch.object(sys, "stdin", io.StringIO(auth_data("stdin@example.com"))):
            self.assertEqual(main(["data", "-"]), 0)
        self.assertEqual(self.store.get("stdin@example.com").email, "stdin@example.com")

    def test_data_accepts_implicit_piped_stdin(self):
        stdin = io.StringIO(auth_data("piped@example.com"))
        stdin.isatty = lambda: False
        with patch.object(sys, "stdin", stdin):
            self.assertEqual(main(["data"]), 0)
        self.assertEqual(self.store.get("piped@example.com").email, "piped@example.com")

    def test_chrome_login_converts_and_stores_cookie_without_printing_it(self):
        output = io.StringIO()
        with (
            patch(
                "gpmc.auth.cli.obtain_oauth_token_native_chrome",
                return_value="browser-cookie",
            ) as browser,
            patch("gpmc.auth.cli.oauth_token_to_auth_data", return_value=auth_data("chrome@example.com")),
            patch.object(sys, "stdout", output),
        ):
            self.assertEqual(main(["chrome", "--chrome-timeout", "5"]), 0)
        browser.assert_called_once_with(
            chrome_path=None, proxy="", timeout=5.0, status=sys.stderr
        )
        self.assertNotIn("browser-cookie", output.getvalue())
        self.assertEqual(self.store.get("chrome@example.com").email, "chrome@example.com")

    def test_token_accepts_file_and_stores_generated_auth_data(self):
        path = Path(self.temporary.name) / "oauth.txt"
        path.write_text("cookie-value", encoding="utf-8")
        generated = auth_data("token@example.com")
        with patch("gpmc.auth.cli.oauth_token_to_auth_data", return_value=generated) as exchange:
            self.assertEqual(main(["token", "--file", str(path)]), 0)
        exchange.assert_called_once_with("cookie-value", proxy="")
        self.assertEqual(self.store.get("token@example.com").email, "token@example.com")

    def test_token_and_data_reject_direct_plus_file(self):
        path = Path(self.temporary.name) / "secret.txt"
        path.write_text("value", encoding="utf-8")
        with self.assertRaises(SystemExit):
            main(["token", "direct", "--file", str(path)])
        with self.assertRaises(SystemExit):
            main(["data", "direct", "--file", str(path)])

    def test_failed_verification_never_saves_credential(self):
        from gpmc.auth.verification import CredentialVerificationError

        self.verify_patch.stop()
        with (
            patch(
                "gpmc.auth.cli.verify_auth_data",
                side_effect=CredentialVerificationError("Google rejected the credential"),
            ),
            patch.object(self.store, "save") as save,
        ):
            self.assertEqual(main(["data", auth_data("invalid@example.com")]), 1)
        save.assert_not_called()
        with self.assertRaises(CredentialStoreError):
            self.store.get("invalid@example.com")
        self.verify_patch.start()

    def test_list_and_remove_do_not_print_credentials(self):
        self.store.save(auth_data("one@example.com"))
        output = io.StringIO()
        with patch.object(sys, "stdout", output):
            self.assertEqual(main(["list"]), 0)
            self.assertEqual(main(["remove", "one@example.com"]), 0)
        self.assertIn("one@example.com", output.getvalue())
        self.assertNotIn("master-token", output.getvalue())
        self.assertEqual(self.store.list_accounts(), [])

    def test_manual_instructions_cover_multiple_input_methods(self):
        output = io.StringIO()
        with patch.object(sys, "stdout", output):
            self.assertEqual(main(["manual"]), 0)
        text = output.getvalue()
        self.assertIn("https://accounts.google.com/EmbeddedSetup", text)
        self.assertIn("--file oauth-token.txt", text)
        self.assertIn("< oauth-token.txt", text)


if __name__ == "__main__":
    unittest.main()
