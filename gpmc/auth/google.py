"""Exchange Embedded Setup OAuth cookies for Google Photos auth data."""

import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

import requests

from .credentials import CredentialError, validate_email

AUTH_ENDPOINT = "https://android.clients.google.com/auth"
GOOGLE_AUTH_EMAIL_HINT = "oauth-token@example.com"
GOOGLE_PLAY_SERVICES_SIG = "38918a453d07199354f8b19af05ec6562ced5788"
GOOGLE_PHOTOS_PACKAGE = "com.google.android.apps.photos"
GOOGLE_PHOTOS_SIG = "24bb24c05e47e0aefa68a58a766179d9b613a600"
GOOGLE_PHOTOS_SERVICE = (
    "oauth2:openid "
    "https://www.googleapis.com/auth/mobileapps.native "
    "https://www.googleapis.com/auth/photos.native"
)
_MAX_RESPONSE_BYTES = 64 * 1024


class GoogleAuthError(RuntimeError):
    """Raised when Google cannot exchange an OAuth cookie."""


@dataclass(frozen=True)
class GoogleAuthExchange:
    """The account email and master token returned by Google."""

    email: str
    master_token: str


def normalize_oauth_token(value: str) -> str:
    """Normalize the value copied from Google's oauth_token cookie."""
    token = value.strip()
    if token.startswith("oauth_token="):
        token = token.removeprefix("oauth_token=")
    if not 16 <= len(token.encode("utf-8")) <= 8192 or "\r" in token or "\n" in token:
        raise GoogleAuthError("enter the oauth_token cookie value from Google Embedded Setup")
    return token


def generate_android_id() -> str:
    """Generate a random 16-character lowercase hexadecimal Android ID."""
    return secrets.token_hex(8)


def parse_google_response(body: str) -> dict[str, str]:
    """Parse Google's line-delimited key=value response."""
    values: dict[str, str] = {}
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value
    return values


def _response_error(code: str) -> GoogleAuthError:
    messages = {
        "BadAuthentication": "Google rejected the oauth_token; obtain a fresh cookie and try again",
        "NeedsBrowser": "Google requires a fresh Embedded Setup sign-in",
        "MissingDroidguard": "Google rejected the device verification data",
    }
    return GoogleAuthError(messages.get(code, f"Google authentication failed with {code}"))


def exchange_oauth_token(
    oauth_token: str,
    android_id: str,
    *,
    endpoint: str = AUTH_ENDPOINT,
    proxy: str = "",
    timeout: float = 30.0,
    session: requests.Session | None = None,
) -> GoogleAuthExchange:
    """Exchange an Embedded Setup cookie for a Google master token and email."""
    form = {
        "accountType": "HOSTED_OR_GOOGLE",
        "Email": GOOGLE_AUTH_EMAIL_HINT,
        "has_permission": "1",
        "add_account": "1",
        "ACCESS_TOKEN": "1",
        "Token": normalize_oauth_token(oauth_token),
        "service": "ac2dm",
        "source": "android",
        "androidId": android_id,
        "device_country": "us",
        "operatorCountry": "us",
        "lang": "en",
        "sdk_version": "17",
        "google_play_services_version": "240913000",
        "client_sig": GOOGLE_PLAY_SERVICES_SIG,
        "callerSig": GOOGLE_PLAY_SERVICES_SIG,
        "droidguard_results": "dummy123",
    }
    headers = {
        "Accept-Encoding": "identity",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "GoogleAuth/1.4",
    }
    client = session or requests.Session()
    owned_session = session is None
    response: requests.Response | None = None
    try:
        if proxy:
            client.proxies = {"http": proxy, "https": proxy}
        response = client.post(
            endpoint,
            data=form,
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
            stream=True,
        )
        if not 200 <= response.status_code < 300:
            raise GoogleAuthError(f"Google authentication returned HTTP {response.status_code}")
        body = response.raw.read(_MAX_RESPONSE_BYTES + 1)
        if len(body) > _MAX_RESPONSE_BYTES:
            raise GoogleAuthError("Google authentication response was too large")
        text = body.decode("utf-8", errors="replace")
    except GoogleAuthError:
        raise
    except requests.RequestException as exc:
        raise GoogleAuthError("contact Google authentication") from exc
    finally:
        if response is not None:
            response.close()
        if owned_session:
            client.close()

    values = parse_google_response(text)
    if code := values.get("Error"):
        raise _response_error(code)
    master_token = values.get("Token", "")
    if not master_token:
        raise GoogleAuthError("Google authentication response did not contain a master token")
    try:
        email = validate_email(values.get("Email", ""))
    except CredentialError as exc:
        raise GoogleAuthError("Google authentication response did not contain a valid account email") from exc
    return GoogleAuthExchange(email=email, master_token=master_token)


def build_google_photos_auth_data(email: str, master_token: str, android_id: str) -> str:
    """Build the URL-encoded auth data consumed by GPMC."""
    values = {
        "androidId": android_id,
        "app": GOOGLE_PHOTOS_PACKAGE,
        "callerPkg": GOOGLE_PHOTOS_PACKAGE,
        "callerSig": GOOGLE_PHOTOS_SIG,
        "client_sig": GOOGLE_PHOTOS_SIG,
        "device_country": "us",
        "Email": email,
        "google_play_services_version": "240913000",
        "lang": "en_US",
        "oauth2_foreground": "1",
        "operatorCountry": "us",
        "sdk_version": "33",
        "service": GOOGLE_PHOTOS_SERVICE,
        "source": "android",
        "Token": master_token,
    }
    return urlencode(sorted(values.items()))


def oauth_token_to_auth_data(
    oauth_token: str,
    *,
    android_id: str | None = None,
    endpoint: str = AUTH_ENDPOINT,
    proxy: str = "",
    timeout: float = 30.0,
    session: requests.Session | None = None,
) -> str:
    """Convert an Embedded Setup cookie into complete GPMC auth data."""
    device_id = android_id or generate_android_id()
    exchange = exchange_oauth_token(
        oauth_token,
        device_id,
        endpoint=endpoint,
        proxy=proxy,
        timeout=timeout,
        session=session,
    )
    return build_google_photos_auth_data(exchange.email, exchange.master_token, device_id)
