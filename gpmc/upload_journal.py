"""Upload journal: records an upload run so an interrupted run can be resumed."""

import base64
import json
import time
from pathlib import Path
from threading import Lock
from typing import Any, Literal

JOURNAL_VERSION = 1

ItemStatus = Literal["pending", "done", "skipped", "failed"]


class UploadJournal:
    """
    The manifest of one upload run, saved next to the account's cache.

    Items start `pending` and move to `done`, `skipped` (already in Google Photos) or `failed`.
    An interrupted run leaves items pending, and `Client.resume_upload()` retries pending and
    failed items with the run's saved options. Re-uploading a half-uploaded file is harmless
    because the hash check skips files that already reached Google Photos.
    The file holds one run at a time; a new run replaces it.
    """

    def __init__(self, path: Path, data: dict[str, Any]) -> None:
        self.path = path
        self.data = data
        self._lock = Lock()
        self._last_save = 0.0

    @classmethod
    def create(cls, path: Path, items: dict[Path, dict[str, Any]], options: dict[str, Any]) -> "UploadJournal":
        """
        Start a new journal.

        Args:
            path: Journal file location.
            items: Mapping of file path to its per-file options (`hash` as bytes or str, `filename`).
            options: The run's upload options, replayed on resume.

        Raises:
            OSError: If the journal cannot be written, so the run could not be resumed.
        """
        journal_items = {}
        for file_path, item_options in items.items():
            hash_value = item_options.get("hash")
            if isinstance(hash_value, bytes):
                hash_value = base64.b64encode(hash_value).decode()
            journal_items[Path(file_path).absolute().as_posix()] = {
                "status": "pending",
                "hash": hash_value,
                "filename": item_options.get("filename"),
                "media_key": None,
                "error": None,
                "in_album": False,
            }
        data = {
            "version": JOURNAL_VERSION,
            "started_at": int(time.time()),
            "options": options,
            "album_done": False,
            "albums": {},
            "items": journal_items,
        }
        journal = cls(path, data)
        journal.save(force=True, raise_errors=True)
        return journal

    @classmethod
    def load(cls, path: Path) -> "UploadJournal | None":
        """Read a journal. Returns None when there is none or it cannot be read."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("version") != JOURNAL_VERSION or not isinstance(data.get("items"), dict):
            return None
        return cls(path, data)

    @property
    def options(self) -> dict[str, Any]:
        return self.data.get("options", {})

    @property
    def items(self) -> dict[str, dict[str, Any]]:
        return self.data["items"]

    def counts(self) -> dict[str, int]:
        """Number of items in each status."""
        result = {"pending": 0, "done": 0, "skipped": 0, "failed": 0}
        with self._lock:
            for item in self.items.values():
                result[item["status"]] = result.get(item["status"], 0) + 1
        return result

    def unfinished(self) -> dict[str, dict[str, Any]]:
        """Items that still need an upload attempt: pending and failed ones."""
        with self._lock:
            return {path: dict(item) for path, item in self.items.items() if item["status"] in ("pending", "failed")}

    def media_keys(self) -> dict[str, str]:
        """Path to media key for every item that reached Google Photos."""
        with self._lock:
            return {path: item["media_key"] for path, item in self.items.items() if item.get("media_key")}

    def album_pending(self) -> dict[str, str]:
        """Path to media key for files that reached Google Photos but are not in their album yet."""
        with self._lock:
            return {path: item["media_key"] for path, item in self.items.items() if item.get("media_key") and not item.get("in_album")}

    def mark(self, file_path: str | Path, status: ItemStatus, media_key: str | None = None, error: str | None = None, durable: bool = False) -> None:
        """
        Record the outcome of one file and save, at most once a second.

        With `durable`, save at once and raise `OSError` if the journal cannot be written.
        """
        key = Path(file_path).absolute().as_posix()
        with self._lock:
            item = self.items.get(key)
            if item is None:
                return
            item["status"] = status
            item["media_key"] = media_key or item.get("media_key")
            item["error"] = error
        self.save(force=durable, raise_errors=durable)

    def albums(self, group: str) -> list[list]:
        """Albums created for an album group so far, as [album media key, item count] pairs."""
        return self.data.setdefault("albums", {}).setdefault(group, [])

    def mark_in_album(self, paths: list[str], group: str, album_key: str, new_album: bool = False) -> None:
        """Record that `paths` were added to `album_key`, and save at once."""
        with self._lock:
            albums = self.data.setdefault("albums", {}).setdefault(group, [])
            if new_album:
                albums.append([album_key, 0])
            for entry in albums:
                if entry[0] == album_key:
                    entry[1] += len(paths)
            for path in paths:
                self.items[path]["in_album"] = True
        self.save(force=True)

    def update_album_done(self) -> bool:
        """Mark the album step done once no file needs an attempt and every uploaded file is in its album."""
        with self._lock:
            done = all(item["status"] not in ("pending", "failed") and (not item.get("media_key") or item.get("in_album")) for item in self.items.values())
            self.data["album_done"] = done
        self.save(force=True)
        return done

    def is_complete(self) -> bool:
        """True when no item is pending or failed and the album step, if any, finished."""
        counts = self.counts()
        options = self.options
        album_pending = bool(options.get("album_name") or options.get("album_id")) and not self.data.get("album_done")
        return counts["pending"] == 0 and counts["failed"] == 0 and not album_pending

    def save(self, force: bool = False, raise_errors: bool = False) -> None:
        """Persist the journal atomically. Without `force`, saves at most once a second. Write errors are ignored unless `raise_errors`."""
        now = time.monotonic()
        # Hold the lock through the write so snapshots are published in order
        with self._lock:
            if not force and now - self._last_save < 1:
                return
            self._last_save = now
            data = json.dumps(self.data, separators=(",", ":"))
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
                tmp_path.write_text(data, encoding="utf-8")
                tmp_path.replace(self.path)
            except OSError:
                if raise_errors:
                    raise

    def remove(self) -> None:
        """Delete the journal file."""
        self.path.unlink(missing_ok=True)
