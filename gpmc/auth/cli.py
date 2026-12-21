"""Command-line interface for GPMC authentication and account management."""

import argparse
import sys
from pathlib import Path
from typing import TextIO

from .credentials import CredentialError
from .google import GoogleAuthError, oauth_token_to_auth_data
from .native_chrome import NativeChromeError, obtain_oauth_token_native_chrome
from .storage import CredentialStore, CredentialStoreError
from .verification import CredentialVerificationError, verify_auth_data

EMBEDDED_SETUP_URL = "https://accounts.google.com/EmbeddedSetup"


def _read_value(
    parser: argparse.ArgumentParser,
    value: str | None,
    file_path: str | None,
    kind: str,
) -> str:
    if value is not None and file_path:
        parser.error(f"{kind} cannot be provided both directly and with --file")
    if file_path:
        try:
            result = Path(file_path).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            parser.error(f"could not read {kind} file: {exc}")
    elif value == "-" or (value is None and not sys.stdin.isatty()):
        result = sys.stdin.read().strip()
    elif value is not None:
        result = value.strip()
    else:
        parser.error(f"provide {kind} directly, with --file, or through stdin")
    if not result:
        parser.error(f"{kind} input is empty")
    return result


def print_manual_instructions(output: TextIO | None = None) -> None:
    """Explain how to obtain an Embedded Setup cookie in a normal browser."""
    if output is None:
        output = sys.stdout
    print(
        f"""
Google OAuth cookie instructions
================================

1. Open this URL in a regular browser:

   {EMBEDDED_SETUP_URL}

2. Sign in with the Google account to use and accept the Embedded Setup prompt.
   The page may continue loading after setup; this is expected.

3. Open developer tools:

   Chrome / Edge:  F12 or Ctrl+Shift+I (Command+Option+I on macOS)
   Firefox:        F12 or Ctrl+Shift+I (Command+Option+I on macOS)
   Safari:         Enable Develop, then select Develop > Show Web Inspector

4. Open cookies for accounts.google.com:

   Chrome / Edge:  Application > Storage > Cookies
   Firefox:        Storage > Cookies
   Safari:         Storage > Cookies

5. Find the cookie named `oauth_token` and copy only its Value.

6. Convert and store it with one of these commands:

   gpmc auth token '<oauth_token value>'
   gpmc auth token --file oauth-token.txt
   gpmc auth token < oauth-token.txt
   gpmc auth token - < oauth-token.txt

The OAuth cookie and resulting auth data are secrets. GPMC does not print the
stored credential. The cookie may expire, so obtain a fresh one if needed.
""".strip(),
        file=output,
    )


def _interactive_menu(parser: argparse.ArgumentParser) -> int | None:
    if not sys.stdin.isatty():
        parser.print_help()
        return 2
    print(
        """
GPMC authentication
===================

  1. Open installed Google Chrome and sign in     [recommended]
  2. Show manual OAuth-cookie instructions
  3. List stored accounts
  q. Quit
""".strip()
    )
    while True:
        try:
            choice = input("\nChoice [1]: ").strip().casefold()
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice in {"", "1"}:
            return _chrome_login(proxy="", chrome_path=None, timeout=300.0)
        if choice == "2":
            print_manual_instructions()
            return 0
        if choice == "3":
            return _list_accounts()
        if choice in {"q", "quit"}:
            return 0
        print("Please enter 1, 2, 3, or q.")


def _store_auth_data(auth_data: str, *, proxy: str = "") -> int:
    try:
        verified = verify_auth_data(auth_data, proxy=proxy)
        account = CredentialStore().save(verified.auth_data)
    except (CredentialError, CredentialVerificationError, CredentialStoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Verified and stored credentials for {account.email}")
    return 0


def _chrome_login(*, proxy: str, chrome_path: str | None, timeout: float) -> int:
    try:
        token = obtain_oauth_token_native_chrome(
            chrome_path=chrome_path,
            proxy=proxy,
            timeout=timeout,
            status=sys.stderr,
        )
        auth_data = oauth_token_to_auth_data(token, proxy=proxy)
    except (NativeChromeError, GoogleAuthError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _store_auth_data(auth_data, proxy=proxy)


def _token_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    token = _read_value(parser, args.value, args.file, "oauth_token")
    try:
        auth_data = oauth_token_to_auth_data(token, proxy=args.proxy)
    except GoogleAuthError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return _store_auth_data(auth_data, proxy=args.proxy)


def _data_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    auth_data = _read_value(parser, args.value, args.file, "auth_data")
    return _store_auth_data(auth_data, proxy=args.proxy)


def _list_accounts() -> int:
    try:
        accounts = CredentialStore().list_accounts()
    except CredentialStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not accounts:
        print("No managed accounts are stored. Run 'gpmc auth' to add one.")
        return 0
    print("Stored accounts:")
    for account in accounts:
        print(f"  {account.email}")
    return 0


def _remove_account(email: str) -> int:
    try:
        CredentialStore().remove(email)
    except CredentialStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Removed credentials for {email}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gpmc auth",
        description="Acquire and manage Google Photos authentication data.",
    )
    commands = parser.add_subparsers(dest="command")

    chrome = commands.add_parser("chrome", help="open installed Chrome and sign in")
    chrome.add_argument("--chrome-path", help="path to the installed Google Chrome executable")
    chrome.add_argument("--chrome-timeout", type=float, default=300.0, metavar="SECONDS")
    chrome.add_argument("--proxy", default="", help="HTTP/HTTPS proxy URL")

    token = commands.add_parser("token", help="exchange an Embedded Setup OAuth cookie")
    token.add_argument("value", nargs="?", help="oauth_token value, or - for stdin")
    token.add_argument("--file", help="read oauth_token from a file")
    token.add_argument("--proxy", default="", help="HTTP/HTTPS proxy URL")
    token.set_defaults(handler=_token_command)

    data = commands.add_parser("data", help="store existing GPMC auth_data")
    data.add_argument("value", nargs="?", help="auth_data value, or - for stdin")
    data.add_argument("--file", help="read auth_data from a file")
    data.add_argument("--proxy", default="", help="HTTP/HTTPS proxy URL used for verification")
    data.set_defaults(handler=_data_command)

    commands.add_parser("manual", help="show manual browser-cookie instructions")
    commands.add_parser("list", help="list managed account emails")
    remove = commands.add_parser("remove", help="remove one managed account")
    remove.add_argument("email", help="account email to remove")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the authentication CLI."""
    parser = build_parser()
    arguments = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(arguments)
    if args.command is None:
        return _interactive_menu(parser) or 0
    if args.command == "chrome":
        return _chrome_login(
            proxy=args.proxy,
            chrome_path=args.chrome_path,
            timeout=args.chrome_timeout,
        )
    if args.command == "manual":
        print_manual_instructions()
        return 0
    if args.command == "list":
        return _list_accounts()
    if args.command == "remove":
        return _remove_account(args.email)
    return args.handler(args, parser)
