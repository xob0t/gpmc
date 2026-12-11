"""Upload statistics: a summary of each run and all-time totals per account."""

import json
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from threading import Lock
from typing import Any


@dataclass
class UploadRunStats:
    """Counters for one upload run. Thread-safe through `record()`."""

    uploaded: int = 0
    uploaded_bytes: int = 0
    skipped: int = 0
    skipped_bytes: int = 0
    failed: int = 0
    hashes_from_cache: int = 0
    network_waits: int = 0
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    _lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def record(self, status: str, size: int = 0) -> None:
        with self._lock:
            if status == "uploaded":
                self.uploaded += 1
                self.uploaded_bytes += size
            elif status == "skipped":
                self.skipped += 1
                self.skipped_bytes += size
            elif status == "failed":
                self.failed += 1

    def count_cached_hash(self) -> None:
        with self._lock:
            self.hashes_from_cache += 1

    def count_network_wait(self) -> None:
        with self._lock:
            self.network_waits += 1

    def finish(self) -> None:
        self.finished_at = time.time()

    @property
    def duration(self) -> float:
        return max((self.finished_at or time.time()) - self.started_at, 0.0)

    @property
    def average_speed(self) -> float:
        """Average upload speed of the run in bytes per second."""
        return self.uploaded_bytes / self.duration if self.duration > 0 else 0.0

    def as_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self) if not f.name.startswith("_")}
        data["duration_seconds"] = round(self.duration, 3)
        data["average_speed_bytes_per_second"] = round(self.average_speed)
        return data


def format_bytes(size: float) -> str:
    """Human-readable binary size, such as `1.5 GiB`."""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(size) < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def summarize_run(stats: UploadRunStats) -> str:
    """One-line summary of a run."""
    parts = [
        f"Uploaded {stats.uploaded} ({format_bytes(stats.uploaded_bytes)})",
        f"already in Google Photos {stats.skipped}",
        f"failed {stats.failed}",
        f"in {format_duration(stats.duration)}",
    ]
    if stats.uploaded_bytes:
        parts.append(f"avg {format_bytes(stats.average_speed)}/s")
    return ", ".join(parts)


class UploadStatsStore:
    """All-time upload totals for an account, kept in a small JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "version": 1,
            "runs": 0,
            "uploaded": 0,
            "uploaded_bytes": 0,
            "skipped": 0,
            "failed": 0,
            "upload_seconds": 0.0,
            "first_upload_at": None,
            "last_upload_at": None,
        }
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except (OSError, ValueError):
            pass
        return defaults

    def add_run(self, run: UploadRunStats) -> dict[str, Any]:
        """Add a finished run to the totals and save them. Saving is best-effort."""
        totals = self.load()
        totals["runs"] += 1
        totals["uploaded"] += run.uploaded
        totals["uploaded_bytes"] += run.uploaded_bytes
        totals["skipped"] += run.skipped
        totals["failed"] += run.failed
        totals["upload_seconds"] = round(totals["upload_seconds"] + (run.duration if run.uploaded else 0.0), 3)
        if run.uploaded:
            finished = int(run.finished_at or time.time())
            totals["first_upload_at"] = totals["first_upload_at"] or int(run.started_at)
            totals["last_upload_at"] = finished
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp_path.write_text(json.dumps(totals, indent=2), encoding="utf-8")
            tmp_path.replace(self.path)
        except OSError:
            pass
        return totals

    @staticmethod
    def describe(totals: dict[str, Any]) -> str:
        """Readable multi-line description of the totals."""
        seconds = totals.get("upload_seconds") or 0
        speed = totals["uploaded_bytes"] / seconds if seconds else 0
        lines = [
            f"Runs:                      {totals['runs']}",
            f"Files uploaded:            {totals['uploaded']} ({format_bytes(totals['uploaded_bytes'])})",
            f"Already in Google Photos:  {totals['skipped']}",
            f"Failed:                    {totals['failed']}",
            f"Time spent uploading:      {format_duration(seconds)}",
            f"Average upload speed:      {format_bytes(speed)}/s",
        ]
        if totals.get("last_upload_at"):
            lines.append(f"Last upload:               {time.strftime('%Y-%m-%d %H:%M', time.localtime(totals['last_upload_at']))}")
        return "\n".join(lines)
