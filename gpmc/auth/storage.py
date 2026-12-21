"""Secure storage for GPMC's managed account credentials."""

import os
import secrets
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .credentials import CredentialError, ParsedCredential, parse_credential


class CredentialStoreError(RuntimeError):
    """Raised when managed credentials cannot be read or written safely."""


@dataclass(frozen=True)
class StoredAccount:
    """A managed account and its credential file."""

    email: str
    path: Path
    credential: ParsedCredential


class CredentialStore:
    """Persist and retrieve account auth data beneath GPMC's home directory."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = Path(home) if home is not None else Path.home()
        self.directory = self.home / ".gpmc" / "accounts"

    def _ensure_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            self.directory.chmod(0o700)
        except OSError as exc:
            raise CredentialStoreError("could not secure the GPMC account directory") from exc

    @staticmethod
    def _read_file(path: Path) -> StoredAccount:
        try:
            credential = parse_credential(path.read_text(encoding="utf-8").strip())
        except (OSError, UnicodeError, CredentialError) as exc:
            raise CredentialStoreError(f"could not read managed account file: {path.name}") from exc
        return StoredAccount(email=credential.email, path=path, credential=credential)

    def list_accounts(self) -> list[StoredAccount]:
        """List valid managed accounts, sorted case-insensitively by email."""
        if not self.directory.exists():
            return []
        if not self.directory.is_dir():
            raise CredentialStoreError("GPMC account storage is not a directory")

        accounts: dict[str, StoredAccount] = {}
        try:
            paths = list(self.directory.glob("*.auth"))
        except OSError as exc:
            raise CredentialStoreError("could not list managed accounts") from exc
        for path in paths:
            try:
                account = self._read_file(path)
            except CredentialStoreError:
                # Invalid or partially written files are not credentials and
                # must not prevent access to other accounts.
                continue
            accounts[account.email.casefold()] = account
        return sorted(accounts.values(), key=lambda account: account.email.casefold())

    def get(self, email: str) -> StoredAccount:
        """Return the stored account matching email."""
        requested = email.strip().casefold()
        for account in self.list_accounts():
            if account.email.casefold() == requested:
                return account
        raise CredentialStoreError(f"no stored account found for {email.strip()}")

    def save(self, auth_data: str) -> StoredAccount:
        """Validate and atomically store auth data, replacing the same account."""
        credential = parse_credential(auth_data)
        self._ensure_directory()

        existing = next(
            (
                account
                for account in self.list_accounts()
                if account.email.casefold() == credential.email.casefold()
            ),
            None,
        )
        target = existing.path if existing else self.directory / f"{secrets.token_hex(16)}.auth"
        temporary_path: Path | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".credential-",
                dir=self.directory,
                text=True,
            )
            temporary_path = Path(temporary_name)
            temporary_path.chmod(0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(credential.auth_data)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            temporary_path.replace(target)
            temporary_path = None
            target.chmod(0o600)
        except OSError as exc:
            raise CredentialStoreError("could not save managed account credentials") from exc
        finally:
            if temporary_path is not None:
                with suppress(OSError):
                    temporary_path.unlink(missing_ok=True)

        return StoredAccount(email=credential.email, path=target, credential=credential)

    def remove(self, email: str) -> None:
        """Remove one managed account without touching its sync database."""
        account = self.get(email)
        try:
            account.path.unlink()
        except OSError as exc:
            raise CredentialStoreError(f"could not remove stored account {account.email}") from exc
