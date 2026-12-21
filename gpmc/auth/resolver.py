"""Resolve explicit and managed credentials without persistently selecting accounts."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from .credentials import ParsedCredential, parse_credential
from .storage import CredentialStore, CredentialStoreError


class AuthResolutionError(ValueError):
    """Raised when a single usable account cannot be resolved."""


def _read_auth_file(path: str | Path) -> str:
    try:
        value = Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise AuthResolutionError(f"could not read auth file: {Path(path).expanduser()}") from exc
    if not value:
        raise AuthResolutionError("auth file is empty")
    return value


def _choose_account(
    accounts: list[str],
    input_func: Callable[[str], str],
    output: TextIO,
) -> str:
    print("Select a Google account:", file=output)
    for index, email in enumerate(accounts, start=1):
        print(f"  {index}. {email}", file=output)
    print("  q. Cancel", file=output)

    while True:
        try:
            answer = input_func("\nAccount: ").strip().casefold()
        except (EOFError, KeyboardInterrupt) as exc:
            raise AuthResolutionError("account selection was cancelled") from exc
        if answer in {"q", "quit"}:
            raise AuthResolutionError("account selection was cancelled")
        try:
            selected = int(answer)
        except ValueError:
            selected = 0
        if 1 <= selected <= len(accounts):
            return accounts[selected - 1]
        print(f"Enter a number from 1 to {len(accounts)}, or q.", file=output)


def resolve_auth_data(
    *,
    auth_data: str = "",
    auth_file: str = "",
    account: str = "",
    interactive: bool = False,
    store: CredentialStore | None = None,
    input_func: Callable[[str], str] = input,
    output: TextIO | None = None,
) -> ParsedCredential:
    """Resolve one credential using explicit, environment, or managed sources."""
    if output is None:
        output = __import__("sys").stderr

    # Explicit and environment sources intentionally fail rather than falling
    # through to managed accounts when their contents are invalid.
    if auth_data:
        return parse_credential(auth_data)
    if auth_file:
        return parse_credential(_read_auth_file(auth_file))
    if env_auth_data := os.getenv("GP_AUTH_DATA"):
        return parse_credential(env_auth_data)

    credential_store = store or CredentialStore()
    try:
        accounts = credential_store.list_accounts()
        if account:
            return credential_store.get(account).credential
    except CredentialStoreError as exc:
        raise AuthResolutionError(str(exc)) from exc

    if not accounts:
        raise AuthResolutionError(
            "no stored account is available; run 'gpmc auth' to add one"
        )
    if len(accounts) == 1:
        return accounts[0].credential
    if not interactive:
        emails = ", ".join(item.email for item in accounts)
        raise AuthResolutionError(
            f"multiple accounts are available ({emails}); select one with --account EMAIL"
        )

    emails = [item.email for item in accounts]
    selected_email = _choose_account(emails, input_func, output)
    return credential_store.get(selected_email).credential
