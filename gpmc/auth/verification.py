"""Verify GPMC auth data with the same request used during normal uploads."""

from .credentials import ParsedCredential, parse_credential


class CredentialVerificationError(RuntimeError):
    """Raised when Google cannot verify otherwise well-formed auth data."""


def _verification_error(code: str) -> CredentialVerificationError:
    messages = {
        "BadAuthentication": "Google rejected the supplied credential; obtain fresh auth data",
        "NeedsBrowser": "Google requires a fresh account sign-in",
        "NeedsPermission": "Google requires additional account permission",
        "MissingDroidguard": "Google rejected the device verification data",
    }
    return CredentialVerificationError(messages.get(code, f"Google rejected the credential ({code})"))


def verify_auth_data(
    auth_data: str,
    *,
    proxy: str = "",
    timeout: int = 30,
) -> ParsedCredential:
    """Verify auth data with Google's Photos bearer-token request before storage."""
    from requests import HTTPError, RequestException, Timeout

    from gpmc.api import Api

    credential = parse_credential(auth_data)
    api = Api(
        credential.auth_data,
        proxy=proxy,
        language=credential.language,
        timeout=timeout,
    )
    try:
        response = api.verify_auth_data()
    except HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status in {401, 403}:
            raise CredentialVerificationError("Google rejected the supplied credential") from exc
        raise CredentialVerificationError("Google could not verify the supplied credential") from exc
    except RequestException as exc:
        if isinstance(exc, Timeout):
            raise CredentialVerificationError("Google credential verification timed out") from exc
        raise CredentialVerificationError("could not contact Google to verify the credential") from exc

    if code := response.get("Error"):
        raise _verification_error(code)
    if not response.get("Auth"):
        raise CredentialVerificationError(
            "Google did not return a bearer token; the credential may be invalid or expired"
        )
    return credential
