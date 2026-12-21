"""Parsing and validation for GPMC Google Photos credentials."""

from dataclasses import dataclass
from email.utils import parseaddr
from urllib.parse import parse_qsl, unquote

_REQUIRED_FIELDS = (
    "androidId",
    "client_sig",
    "callerSig",
    "device_country",
    "Email",
    "google_play_services_version",
    "lang",
    "oauth2_foreground",
    "sdk_version",
    "service",
    "Token",
)


class CredentialError(ValueError):
    """Raised when auth data is malformed or incomplete."""


@dataclass(frozen=True)
class ParsedCredential:
    """Validated auth data and its commonly used account properties."""

    auth_data: str
    email: str
    language: str


def validate_email(value: str) -> str:
    """Validate and return an account email without allowing display names."""
    name, address = parseaddr(value.strip())
    if (
        name
        or not address
        or address != value.strip()
        or address.count("@") != 1
        or any(character.isspace() for character in address)
    ):
        raise CredentialError("auth data contains an invalid Email value")
    local, domain = address.rsplit("@", 1)
    if not local or not domain:
        raise CredentialError("auth data contains an invalid Email value")
    return address


def parse_credential(auth_data: str) -> ParsedCredential:
    """Validate an auth-data query string and return its account metadata."""
    if not isinstance(auth_data, str) or not auth_data.strip():
        raise CredentialError("auth data cannot be empty")

    normalized = auth_data.strip()
    try:
        pairs = parse_qsl(normalized, keep_blank_values=True, strict_parsing=True, encoding="utf-8", errors="strict")
    except (UnicodeError, ValueError) as exc:
        raise CredentialError("auth data is not a valid query string") from exc

    values: dict[str, str] = {}
    for key, value in pairs:
        if key in values:
            raise CredentialError(f"auth data contains duplicate field: {key}")
        values[key] = value

    missing = [field for field in _REQUIRED_FIELDS if not values.get(field)]
    if missing:
        raise CredentialError("auth data is missing required fields: " + ", ".join(missing))

    # parse_qsl already decodes values; unquote is intentionally retained for
    # compatibility with older auth strings that contain doubly encoded email.
    email = validate_email(unquote(values["Email"]))
    return ParsedCredential(auth_data=normalized, email=email, language=values["lang"])
