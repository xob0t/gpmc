import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from requests import ConnectionError, HTTPError, Response, Timeout

from gpmc.auth.verification import CredentialVerificationError, verify_auth_data


def auth_data(token="master-token"):
    return urlencode(
        {
            "androidId": "0123456789abcdef",
            "client_sig": "client",
            "callerSig": "caller",
            "device_country": "us",
            "Email": "person@example.com",
            "google_play_services_version": "240913000",
            "lang": "en_US",
            "oauth2_foreground": "1",
            "sdk_version": "33",
            "service": "oauth2:photos.native",
            "Token": token,
        }
    )


class CredentialVerificationTest(unittest.TestCase):
    @patch("gpmc.api.Api.verify_auth_data")
    def test_valid_auth_response_is_returned(self, get_auth_token):
        get_auth_token.return_value = {"Auth": "short-lived-bearer", "Expiry": "9999999999"}
        credential = verify_auth_data(auth_data(), proxy="http://proxy", timeout=15)

        self.assertEqual(credential.email, "person@example.com")
        self.assertIn("master-token", credential.auth_data)
        self.assertTrue(get_auth_token.called)

    @patch("gpmc.api.Api.verify_auth_data", return_value={"Error": "BadAuthentication"})
    def test_bad_authentication_has_safe_message(self, _get_auth_token):
        secret = "secret-master-token"
        with self.assertRaises(CredentialVerificationError) as caught:
            verify_auth_data(auth_data(secret))
        self.assertIn("fresh auth data", str(caught.exception))
        self.assertNotIn(secret, str(caught.exception))

    @patch("gpmc.api.Api.verify_auth_data", return_value={"Expiry": "9999999999"})
    def test_missing_bearer_token_is_rejected(self, _get_auth_token):
        with self.assertRaisesRegex(CredentialVerificationError, "invalid or expired"):
            verify_auth_data(auth_data())

    @patch("gpmc.api.Api.verify_auth_data", side_effect=Timeout("secret request details"))
    def test_timeout_has_safe_message(self, _get_auth_token):
        with self.assertRaisesRegex(CredentialVerificationError, "timed out") as caught:
            verify_auth_data(auth_data())
        self.assertNotIn("secret request details", str(caught.exception))

    @patch("gpmc.api.Api.verify_auth_data", side_effect=ConnectionError("secret host"))
    def test_connection_error_has_safe_message(self, _get_auth_token):
        with self.assertRaisesRegex(CredentialVerificationError, "could not contact Google") as caught:
            verify_auth_data(auth_data())
        self.assertNotIn("secret host", str(caught.exception))

    @patch("gpmc.api.Api.verify_auth_data")
    def test_unauthorized_response_is_rejected(self, get_auth_token):
        response = Response()
        response.status_code = 401
        get_auth_token.side_effect = HTTPError("secret response", response=response)
        with self.assertRaisesRegex(CredentialVerificationError, "rejected"):
            verify_auth_data(auth_data())

    def test_structurally_invalid_credential_does_not_contact_google(self):
        with patch("gpmc.api.Api.verify_auth_data") as request, self.assertRaises(ValueError):
            verify_auth_data("invalid")
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
