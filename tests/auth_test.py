import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs

from gpmc.auth import (
    GoogleAuthError,
    build_google_photos_auth_data,
    exchange_oauth_token,
    generate_android_id,
    normalize_oauth_token,
    oauth_token_to_auth_data,
    parse_credential,
)


class CredentialParsingTest(unittest.TestCase):
    def valid_data(self, **overrides):
        values = {
            "androidId": "0123456789abcdef",
            "client_sig": "client",
            "callerSig": "caller",
            "device_country": "us",
            "Email": "person%40example.com",
            "google_play_services_version": "240913000",
            "lang": "en_US",
            "oauth2_foreground": "1",
            "sdk_version": "33",
            "service": "oauth2%3Aphotos.native",
            "Token": "master=value=with=equals",
        }
        values.update(overrides)
        return "&".join(f"{key}={value}" for key, value in values.items())

    def test_parses_required_fields_and_equals_in_token(self):
        credential = parse_credential(self.valid_data())
        self.assertEqual(credential.email, "person@example.com")
        self.assertEqual(credential.language, "en_US")
        self.assertIn("master=value=with=equals", credential.auth_data)

    def test_rejects_missing_fields_without_exposing_auth_data(self):
        auth_data = self.valid_data(Token="")
        with self.assertRaisesRegex(ValueError, "Token"):
            parse_credential(auth_data)

    def test_rejects_duplicate_fields(self):
        with self.assertRaisesRegex(ValueError, "duplicate field"):
            parse_credential(self.valid_data() + "&Token=duplicate")

    def test_rejects_invalid_email(self):
        with self.assertRaisesRegex(ValueError, "invalid Email"):
            parse_credential(self.valid_data(Email="not-an-email"))


class GoogleAuthTest(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.response = Mock()
        self.response.status_code = 200
        self.response.raw.read.return_value = b"Token=master=value=with=equals\nEmail=person@example.com\n"
        self.session.post.return_value = self.response

    def test_normalizes_oauth_token(self):
        self.assertEqual(normalize_oauth_token(" oauth_token=test-cookie-value "), "test-cookie-value")

    def test_rejects_short_oauth_token(self):
        with self.assertRaises(GoogleAuthError):
            normalize_oauth_token("short")

    def test_generates_android_id(self):
        self.assertRegex(generate_android_id(), r"^[0-9a-f]{16}$")

    def test_exchanges_cookie_without_following_redirects(self):
        exchange = exchange_oauth_token(
            "test-oauth-cookie-value",
            "0123456789abcdef",
            session=self.session,
            timeout=12,
        )
        self.assertEqual(exchange.email, "person@example.com")
        self.assertEqual(exchange.master_token, "master=value=with=equals")
        _, kwargs = self.session.post.call_args
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["data"]["Token"], "test-oauth-cookie-value")
        self.assertEqual(kwargs["data"]["androidId"], "0123456789abcdef")
        self.assertEqual(kwargs["headers"]["User-Agent"], "GoogleAuth/1.4")

    def test_bad_authentication_does_not_leak_cookie(self):
        cookie = "secret-oauth-cookie-value"
        self.response.raw.read.return_value = b"Error=BadAuthentication\n"
        with self.assertRaises(GoogleAuthError) as caught:
            exchange_oauth_token(cookie, "0123456789abcdef", session=self.session)
        self.assertNotIn(cookie, str(caught.exception))
        self.assertIn("fresh cookie", str(caught.exception))

    def test_rejects_redirect_status(self):
        self.response.status_code = 302
        with self.assertRaisesRegex(GoogleAuthError, "HTTP 302"):
            exchange_oauth_token("test-oauth-cookie-value", "0123456789abcdef", session=self.session)

    def test_builds_complete_auth_data(self):
        auth_data = oauth_token_to_auth_data(
            "test-oauth-cookie-value",
            android_id="0123456789abcdef",
            session=self.session,
        )
        values = parse_qs(auth_data, keep_blank_values=True)
        self.assertEqual(values["androidId"], ["0123456789abcdef"])
        self.assertEqual(values["Email"], ["person@example.com"])
        self.assertEqual(values["Token"], ["master=value=with=equals"])
        self.assertEqual(values["app"], ["com.google.android.apps.photos"])
        parse_credential(auth_data)

    def test_builder_produces_parseable_data(self):
        auth_data = build_google_photos_auth_data(
            "person@example.com", "master=value", "0123456789abcdef"
        )
        parsed = parse_credential(auth_data)
        self.assertEqual(parsed.email, "person@example.com")


if __name__ == "__main__":
    unittest.main()
