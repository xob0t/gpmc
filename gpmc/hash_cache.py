"""Persistent SHA-1 cache so files that did not change are never hashed twice."""

import base64
import json
import sys
from pathlib import Path
from threading import Lock

DEFAULT_HASH_CACHE_PATH = Path.home() / ".gpmc" / "sha1.cache.json"


def _cache_key(file_path: Path) -> str:
    """Normalize a path into a stable key: absolute, symlink-free, lowercased on Windows."""
    try:
        key = str(file_path.resolve())
    except OSError:
        key = str(file_path.absolute())
    if sys.platform == "win32":
        key = key.lower()
    return key


class HashCache:
    """
    Maps a file path to (size, mtime, sha1).

    A cached hash is reused only while the file keeps the same size and modification time.
    The cache is safe to use from several upload threads. A missing or unreadable cache file
    is treated as an empty cache; saving is best-effort.
    """

    def __init__(self, path: str | Path | None = DEFAULT_HASH_CACHE_PATH) -> None:
        """
        Args:
            path: Where the cache is stored. `None` keeps the cache in memory only.
        """
        self.path = Path(path) if path else None
        self._lock = Lock()
        self._dirty = False
        self._entries: dict[str, dict] = {}
        if self.path and self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._entries = loaded
            except (OSError, ValueError):
                self._entries = {}

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, file_path: str | Path) -> bytes | None:
        """Return the cached SHA-1 digest of `file_path`, or None if unknown or the file changed."""
        file_path = Path(file_path)
        key = _cache_key(file_path)
        try:
            stat = file_path.stat()
        except OSError:
            with self._lock:
                if self._entries.pop(key, None) is not None:
                    self._dirty = True
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and not isinstance(entry, dict):
                del self._entries[key]
                self._dirty = True
                return None
        if entry is None or entry.get("size") != stat.st_size or entry.get("mtime") != stat.st_mtime_ns:
            return None
        try:
            digest = base64.b64decode(entry["sha1"], validate=True)
        except (KeyError, TypeError, ValueError):
            digest = b""
        if len(digest) != 20:
            with self._lock:
                self._entries.pop(key, None)
                self._dirty = True
            return None
        return digest

    def put(self, file_path: str | Path, sha1_hash: bytes, hashed_version: tuple[int, int] | None = None) -> None:
        """
        Remember the SHA-1 digest of `file_path` for its current size and modification time.

        Args:
            hashed_version: (size, mtime_ns) taken before hashing. When given, nothing is stored
                if the file changed since, because the digest may belong to an older version.
        """
        file_path = Path(file_path)
        try:
            stat = file_path.stat()
        except OSError:
            return
        if hashed_version is not None and hashed_version != (stat.st_size, stat.st_mtime_ns):
            return
        entry = {"size": stat.st_size, "mtime": stat.st_mtime_ns, "sha1": base64.b64encode(sha1_hash).decode()}
        with self._lock:
            self._entries[_cache_key(file_path)] = entry
            self._dirty = True

    def save(self) -> None:
        """Write the cache to disk atomically if it changed. Errors are ignored."""
        if not self.path:
            return
        with self._lock:
            if not self._dirty:
                return
            data = json.dumps(self._entries, separators=(",", ":"))
            self._dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp_path.write_text(data, encoding="utf-8")
            tmp_path.replace(self.path)
        except OSError:
            with self._lock:
                self._dirty = True
