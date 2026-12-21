import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gpmc.auth import CredentialStore, CredentialStoreError, parse_credential


def auth_data(email="person@example.com", token="master-token"):
    values = {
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
    from urllib.parse import urlencode

    return urlencode(values)


class CredentialStoreTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.store = CredentialStore(home=self.home)

    def tearDown(self):
        self.temporary.cleanup()

    def test_saves_and_loads_private_credential(self):
        saved = self.store.save(auth_data())

        self.assertEqual(saved.email, "person@example.com")
        self.assertEqual(saved.path.parent, self.home / ".gpmc" / "accounts")
        self.assertEqual(saved.credential, parse_credential(auth_data()))
        self.assertEqual(saved.path.read_text(encoding="utf-8"), auth_data() + "\n")
        if os.name != "nt":
            self.assertEqual(saved.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(saved.path.parent.stat().st_mode & 0o777, 0o700)

    def test_replaces_existing_account_case_insensitively(self):
        first = self.store.save(auth_data(token="old-token"))
        second = self.store.save(auth_data(email="PERSON@example.com", token="new-token"))

        self.assertEqual(first.path, second.path)
        self.assertEqual(len(self.store.list_accounts()), 1)
        self.assertEqual(self.store.get("person@example.com").credential.auth_data, second.credential.auth_data)
        self.assertIn("new-token", second.path.read_text(encoding="utf-8"))
        self.assertNotIn("old-token", second.path.read_text(encoding="utf-8"))

    def test_lists_multiple_accounts_without_selection(self):
        self.store.save(auth_data("second@example.com"))
        self.store.save(auth_data("first@example.com"))

        self.assertEqual(
            [account.email for account in self.store.list_accounts()],
            ["first@example.com", "second@example.com"],
        )
        self.assertFalse(any(path.name in {"selected", "default"} for path in self.store.directory.iterdir()))

    def test_ignores_invalid_account_files(self):
        self.store.save(auth_data("valid@example.com"))
        self.store.directory.joinpath("broken.auth").write_text("not-auth-data", encoding="utf-8")

        self.assertEqual([account.email for account in self.store.list_accounts()], ["valid@example.com"])

    def test_remove_does_not_touch_account_database(self):
        account = self.store.save(auth_data())
        database = self.home / ".gpmc" / account.email / "storage.db"
        database.parent.mkdir(parents=True)
        database.write_text("cache", encoding="utf-8")

        self.store.remove(account.email)

        self.assertEqual(self.store.list_accounts(), [])
        self.assertEqual(database.read_text(encoding="utf-8"), "cache")

    def test_missing_account_has_safe_error(self):
        secret = "master-secret"
        with self.assertRaises(CredentialStoreError) as caught:
            self.store.get("missing@example.com")
        self.assertNotIn(secret, str(caught.exception))

    def test_failed_replace_preserves_previous_file(self):
        account = self.store.save(auth_data(token="old-token"))
        with patch("pathlib.Path.replace", side_effect=OSError("disk failure")), self.assertRaises(CredentialStoreError):
            self.store.save(auth_data(token="new-token"))

        self.assertIn("old-token", account.path.read_text(encoding="utf-8"))
        self.assertNotIn("new-token", account.path.read_text(encoding="utf-8"))

    def test_rejects_invalid_auth_data_before_creating_directory(self):
        with self.assertRaises(ValueError):
            self.store.save("invalid")
        self.assertFalse(self.store.directory.exists())


if __name__ == "__main__":
    unittest.main()
