import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gpmc import Client
from gpmc.auth import AuthResolutionError, CredentialStore, resolve_auth_data
from gpmc.auth.credentials import ParsedCredential


def auth_data(email="person@example.com", token="master-token"):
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
            "Token": token,
        }
    )


class AuthResolverTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = CredentialStore(home=Path(self.temporary.name))

    def tearDown(self):
        self.temporary.cleanup()

    def test_explicit_auth_data_has_highest_precedence(self):
        self.store.save(auth_data("stored@example.com"))
        with patch.dict("os.environ", {"GP_AUTH_DATA": auth_data("env@example.com")}):
            resolved = resolve_auth_data(auth_data=auth_data("explicit@example.com"), store=self.store)
        self.assertEqual(resolved.email, "explicit@example.com")

    def test_auth_file_precedes_environment(self):
        path = Path(self.temporary.name) / "auth.txt"
        path.write_text(auth_data("file@example.com"), encoding="utf-8")
        with patch.dict("os.environ", {"GP_AUTH_DATA": auth_data("env@example.com")}):
            resolved = resolve_auth_data(auth_file=str(path), store=self.store)
        self.assertEqual(resolved.email, "file@example.com")

    def test_empty_environment_value_does_not_fall_through(self):
        self.store.save(auth_data("stored@example.com"))
        with patch.dict("os.environ", {"GP_AUTH_DATA": ""}, clear=True), self.assertRaises(ValueError):
            resolve_auth_data(store=self.store)

    def test_environment_precedes_stored_accounts(self):
        self.store.save(auth_data("stored@example.com"))
        with patch.dict("os.environ", {"GP_AUTH_DATA": auth_data("env@example.com")}):
            resolved = resolve_auth_data(account="stored@example.com", store=self.store)
        self.assertEqual(resolved.email, "env@example.com")

    def test_single_stored_account_is_automatic(self):
        self.store.save(auth_data("only@example.com"))
        with patch.dict("os.environ", {}, clear=True):
            resolved = resolve_auth_data(store=self.store)
        self.assertEqual(resolved.email, "only@example.com")

    def test_account_selects_one_of_multiple(self):
        self.store.save(auth_data("one@example.com"))
        self.store.save(auth_data("two@example.com"))
        with patch.dict("os.environ", {}, clear=True):
            resolved = resolve_auth_data(account="two@example.com", store=self.store)
        self.assertEqual(resolved.email, "two@example.com")

    def test_multiple_accounts_fail_non_interactively(self):
        self.store.save(auth_data("one@example.com"))
        self.store.save(auth_data("two@example.com"))
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(AuthResolutionError, "--account"):
            resolve_auth_data(store=self.store, interactive=False)

    def test_multiple_accounts_prompt_interactively(self):
        self.store.save(auth_data("one@example.com"))
        self.store.save(auth_data("two@example.com"))
        output = io.StringIO()
        with patch.dict("os.environ", {}, clear=True):
            resolved = resolve_auth_data(
                store=self.store,
                interactive=True,
                input_func=lambda prompt: "2",
                output=output,
            )
        self.assertEqual(resolved.email, "two@example.com")
        self.assertIn("two@example.com", output.getvalue())

    def test_client_uses_non_interactive_resolver_and_email_cache(self):
        value = auth_data("client@example.com")
        resolved = ParsedCredential(value, "client@example.com", "en_US")
        with (
            patch("gpmc.client.resolve_auth_data", return_value=resolved) as resolver,
            patch("gpmc.client.Api") as api,
            patch.object(Client, "_add_raw_mimetypes"),
            patch("pathlib.Path.home", return_value=Path(self.temporary.name)),
        ):
            client = Client(account="client@example.com")

        resolver.assert_called_once_with(
            auth_data="", auth_file="", account="client@example.com", interactive=False
        )
        api.assert_called_once()
        self.assertEqual(client.cache_dir, Path(self.temporary.name) / ".gpmc" / "client@example.com")

    def test_no_accounts_has_setup_guidance(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(AuthResolutionError, "gpmc auth"):
            resolve_auth_data(store=self.store)

    def test_invalid_explicit_input_does_not_fall_through(self):
        self.store.save(auth_data())
        with self.assertRaises(ValueError):
            resolve_auth_data(auth_data="invalid", store=self.store)

    def test_empty_auth_file_fails_safely(self):
        path = Path(self.temporary.name) / "empty.txt"
        path.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(AuthResolutionError, "auth file is empty"):
            resolve_auth_data(auth_file=str(path), store=self.store)


if __name__ == "__main__":
    unittest.main()
