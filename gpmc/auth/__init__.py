"""Google Photos credential acquisition and validation helpers."""

from .credentials import ParsedCredential, parse_credential
from .google import (
    GoogleAuthError,
    GoogleAuthExchange,
    build_google_photos_auth_data,
    exchange_oauth_token,
    generate_android_id,
    normalize_oauth_token,
    oauth_token_to_auth_data,
)
from .native_chrome import (
    NativeChromeError,
    find_chrome_executable,
    obtain_oauth_token_native_chrome,
)
from .resolver import AuthResolutionError, resolve_auth_data
from .storage import CredentialStore, CredentialStoreError, StoredAccount

__all__ = [
    "AuthResolutionError",
    "CredentialStore",
    "CredentialStoreError",
    "StoredAccount",
    "GoogleAuthError",
    "NativeChromeError",
    "GoogleAuthExchange",
    "ParsedCredential",
    "build_google_photos_auth_data",
    "exchange_oauth_token",
    "generate_android_id",
    "find_chrome_executable",
    "normalize_oauth_token",
    "oauth_token_to_auth_data",
    "obtain_oauth_token_native_chrome",
    "parse_credential",
    "resolve_auth_data",
]
