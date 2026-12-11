import mimetypes
import os
import re
import signal
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import IO, Any, Literal, TypedDict

from rich.console import Group
from rich.live import Live
from rich.progress import (
    DownloadColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)

from . import utils
from .api import DEFAULT_TIMEOUT, Api
from .db import Storage
from .db_update_parser import parse_db_update
from .exceptions import SyncCycleError
from .hash_cache import DEFAULT_HASH_CACHE_PATH, HashCache
from .hash_handler import calculate_sha1_hash, convert_sha1_hash
from .models import MediaItem
from .network import is_network_error, wait_for_network
from .rate_limit import RateLimiter, parse_rate
from .stats import UploadRunStats, UploadStatsStore, summarize_run
from .upload_journal import ItemStatus, UploadJournal

# Make Ctrl+C work for cancelling threads
signal.signal(signal.SIGINT, signal.SIG_DFL)

ALBUM_ITEM_LIMIT = 20000  # Maximum number of items per album
ALBUM_BATCH_SIZE = 500  # Number of items to add per API call
DEFAULT_NETWORK_WAIT = 30 * 60  # Seconds to wait for a lost connection before failing a file
NETWORK_RETRIES = 5  # Times one file is retried after the connection came back


LogLevel = Literal["INFO", "DEBUG", "WARNING", "ERROR", "CRITICAL"]
UploadPhase = Literal["hashing", "checking", "uploading", "finalizing", "complete", "skipped", "error"]


class UploadOptions(TypedDict, total=False):
    """Options for uploading a single file."""

    hash: bytes | str | None
    """The file's SHA-1 hash (bytes, hex string, or Base64 string)."""
    filename: str | None
    """Custom filename to use instead of the actual filename."""


TargetMapping = Mapping[Path, bytes | str | None | UploadOptions]


class UploadProgressEvent(TypedDict):
    """Machine-readable progress for an upload operation."""

    version: int
    type: Literal["progress"]
    operation: Literal["upload"]
    phase: UploadPhase
    path: str
    filename: str
    bytes_completed: int
    bytes_total: int


ProgressCallback = Callable[[UploadProgressEvent], None]


class _ProgressReader:
    """Proxy a binary file and periodically report bytes consumed by requests."""

    def __init__(self, file: IO[bytes], total: int, callback: Callable[[int, int], None], rate_limiter: "RateLimiter | None" = None) -> None:
        self._file = file
        self._rate_limiter = rate_limiter
        self._total = total
        self._callback = callback
        self._completed = 0
        self._last_report = 0.0

    def read(self, size: int = -1) -> bytes:
        data = self._file.read(size)
        if self._rate_limiter and data:
            self._rate_limiter.acquire(len(data))
        self._completed += len(data)
        now = time.monotonic()
        if now - self._last_report >= 0.25 or not data or self._completed >= self._total:
            self._last_report = now
            self._callback(self._completed, self._total)
        return data

    def __getattr__(self, name: str) -> Any:
        return getattr(self._file, name)


class Client:
    """Google Photos Mobile Client based on the reverse-engineered mobile API."""

    def __init__(
        self,
        auth_data: str = "",
        proxy: str = "",
        language: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        log_level: LogLevel = "INFO",
        hash_cache: bool | str | Path = True,
    ) -> None:
        """
        Google Photos Mobile Client based on the reverse-engineered mobile API.

        Args:
            auth_data: Google authentication data string. If not provided, will attempt to use
                      the `GP_AUTH_DATA` environment variable.
            proxy: Proxy url `protocol://username:password@ip:port`.
            language: Accept-Language header value. If not provided, will attempt to parse from auth_data. Fallback value is `en_US`.
            log_level: Logging level to use. Must be one of "INFO", "DEBUG", "WARNING",
                      "ERROR", or "CRITICAL". Defaults to "INFO".
            timeout: Requests timeout, seconds. Defaults to DEFAULT_TIMEOUT.
            hash_cache: Reuse SHA-1 hashes of files that did not change since they were last hashed.
                      True keeps the cache in `~/.gpmc/sha1.cache.json`, a path keeps it there,
                      False turns it off.

        Raises:
            ValueError: If no auth_data is provided and GP_AUTH_DATA environment variable is not set.
            requests.HTTPError: If the authentication request fails.
        """
        self.logger = utils.create_logger(log_level)
        self.valid_mimetypes = ["image/", "video/"]
        self._add_raw_mimetypes()
        self.timeout = timeout
        self.auth_data = self._handle_auth_data(auth_data)
        self.language = language or utils.parse_language(self.auth_data) or "en_US"
        email = utils.parse_email(self.auth_data)
        self.logger.info(f"User: {email}")
        self.logger.info(f"Language: {self.language}")
        self.api = Api(self.auth_data, proxy=proxy, language=self.language, timeout=timeout)
        self.cache_dir = Path.home() / ".gpmc" / email
        self.db_path = self.cache_dir / "storage.db"
        self.proxy = proxy
        if hash_cache is True:
            self.hash_cache: HashCache | None = HashCache(DEFAULT_HASH_CACHE_PATH)
        elif hash_cache:
            self.hash_cache = HashCache(hash_cache)
        else:
            self.hash_cache = None
        self.last_run_stats: UploadRunStats | None = None
        self._log_lock = Lock()

    @property
    def journal_path(self) -> Path:
        """Upload journal of the last unfinished run, used by `resume_upload()`."""
        return self.cache_dir / "upload-journal.json"

    @property
    def stats_path(self) -> Path:
        """All-time upload totals of this account."""
        return self.cache_dir / "stats.json"

    def _handle_auth_data(self, auth_data: str | None) -> str:
        """
        Validate and return authentication data.

        Args:
            auth_data: Authentication data string.

        Returns:
            str: Validated authentication data.

        Raises:
            ValueError: If no auth_data is provided and GP_AUTH_DATA environment variable is not set.
        """
        if auth_data:
            return auth_data

        env_auth = os.getenv("GP_AUTH_DATA")
        if env_auth is not None:
            return env_auth

        raise ValueError("`GP_AUTH_DATA` environment variable not set. Create it or provide `auth_data` as an argument.")

    def _log_failed_or_skipped(self, filepath: str, status: str, reason: str) -> None:
        """Log a failed or skipped file to the dedicated log."""
        log_file = Path("failed_skipped_files.log")
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._log_lock:
            try:
                with log_file.open("a", encoding="utf-8") as f:
                    f.write(f"[{timestamp}] {status}: {filepath} - {reason}\n")
            except Exception as e:
                self.logger.debug(f"Failed to write to failed/skipped files log: {e}")

    def _resolve_hash(self, file_path: Path, hash_value: bytes | str | None, progress: Progress, file_progress_id: TaskID, report: Callable, run_stats: UploadRunStats | None) -> tuple[bytes, str]:
        """Return the file's SHA-1 as (bytes, base64), from the caller, the hash cache, or by hashing the file."""
        if hash_value:
            return convert_sha1_hash(hash_value)
        if self.hash_cache is not None and (cached := self.hash_cache.get(file_path)) is not None:
            if run_stats:
                run_stats.count_cached_hash()
            return convert_sha1_hash(cached)
        for _ in range(3):
            before = file_path.stat()
            hash_bytes, hash_b64 = calculate_sha1_hash(file_path, progress, file_progress_id, lambda completed, _total: report("hashing", completed))
            after = file_path.stat()
            if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
                if self.hash_cache is not None:
                    self.hash_cache.put(file_path, hash_bytes, hashed_version=(before.st_size, before.st_mtime_ns))
                return hash_bytes, hash_b64
            self.logger.warning(f"{file_path.name} changed while it was hashed, hashing it again")
        raise RuntimeError(f"{file_path} keeps changing while it is hashed")

    def _upload_file(
        self,
        file_path: str | Path,
        hash_value: bytes | str | None,
        progress: Progress,
        force_upload: bool,
        use_quota: bool,
        saver: bool,
        delete_from_host: bool = False,
        filename: str | None = None,
        skip_existing_filenames: bool = False,
        progress_callback: ProgressCallback | None = None,
        run_stats: UploadRunStats | None = None,
        journal: UploadJournal | None = None,
        rate_limiter: RateLimiter | None = None,
        network_wait: float = 0,
    ) -> dict[str, str]:
        """
        Upload a single file to Google Photos.

        Args:
            file_path: Path to the file to upload, can be string or Path object.
            hash_value: The file's SHA-1 hash, represented as bytes, a hexadecimal string,
                    or a Base64-encoded string.
            progress: Rich Progress object for tracking upload progress.
            force_upload: Whether to upload the file even if it's already present in Google Photos.
            use_quota: Uploaded files will count against your Google Photos storage quota.
            saver: Upload files in storage saver quality.
            delete_from_host: Whether to delete the file from host immediately after successful upload.
            filename: Custom filename to use instead of the actual filename.
            skip_existing_filenames: Skip uploading if a file with the same name already exists in local cache.
            progress_callback: Optional callback receiving versioned upload progress events.
            run_stats: Counters of the current run, updated with this file's outcome.
            journal: Upload journal of the current run, updated with this file's outcome.
            rate_limiter: Shared limiter capping the total upload speed.
            network_wait: When the connection drops, wait up to this many seconds for it to return
                and retry the file. 0 fails the file at once.

        Returns:
            dict[str, str]: A dictionary mapping the absolute file path to its Google Photos media key.

        Raises:
            FileNotFoundError: If the file does not exist.
            IOError: If there are issues reading the file.
            ValueError: If the file is empty or cannot be processed.
        """

        file_path = Path(file_path)
        file_progress_id = progress.add_task(description="")
        try:
            network_retries = 0
            while True:
                try:
                    result, status, size = self._upload_file_attempt(
                        file_path,
                        hash_value,
                        progress,
                        file_progress_id,
                        force_upload=force_upload,
                        use_quota=use_quota,
                        saver=saver,
                        delete_from_host=delete_from_host,
                        filename=filename,
                        progress_callback=progress_callback,
                        run_stats=run_stats,
                        rate_limiter=rate_limiter,
                        journal=journal,
                    )
                    break
                except Exception as e:
                    if network_wait <= 0 or network_retries >= NETWORK_RETRIES or not is_network_error(e):
                        raise
                    network_retries += 1
                    if run_stats:
                        run_stats.count_network_wait()
                    self.logger.warning(f"Network problem while uploading {file_path.name}: {e}. Waiting for the connection to return...")
                    progress.update(task_id=file_progress_id, description=f"Waiting for network: {file_path.name}")
                    if not wait_for_network(network_wait, proxy=self.proxy):
                        raise
                    self.logger.info(f"Connection is back. Retrying {file_path.name}")
            if run_stats:
                run_stats.record(status, size)
            if journal:
                journal.mark(file_path, "done" if status == "uploaded" else "skipped", media_key=next(iter(result.values())))
            return result
        except Exception as e:
            self.logger.error(f"Error uploading file {file_path}: {e}")
            self._log_failed_or_skipped(file_path.absolute().as_posix(), "FAIL", str(e))
            if run_stats:
                run_stats.record("failed")
            if journal:
                journal.mark(file_path, "failed", error=str(e))
            raise
        finally:
            progress.update(file_progress_id, visible=False)

    def _upload_file_attempt(
        self,
        file_path: Path,
        hash_value: bytes | str | None,
        progress: Progress,
        file_progress_id: TaskID,
        force_upload: bool,
        use_quota: bool,
        saver: bool,
        delete_from_host: bool,
        filename: str | None,
        progress_callback: ProgressCallback | None,
        run_stats: UploadRunStats | None,
        rate_limiter: RateLimiter | None,
        journal: UploadJournal | None = None,
    ) -> tuple[dict[str, str], Literal["uploaded", "skipped"], int]:
        """One attempt at uploading a file. Returns (path to media key, outcome, file size)."""

        def delete_from_host_file(status: ItemStatus, media_key: str) -> None:
            # Record the media key durably first: once the file is gone, the journal is the only trace of it
            if journal:
                journal.mark(file_path, status, media_key=media_key, durable=True)
            self.logger.info(f"{file_path} deleting from host")
            file_path.unlink()

        file_size = file_path.stat().st_size
        effective_filename = filename if filename else file_path.name

        def report(phase: UploadPhase, completed: int = 0) -> None:
            if not progress_callback:
                return
            event: UploadProgressEvent = {
                "version": 1,
                "type": "progress",
                "operation": "upload",
                "phase": phase,
                "path": file_path.absolute().as_posix(),
                "filename": effective_filename,
                "bytes_completed": completed,
                "bytes_total": file_size,
            }
            try:
                progress_callback(event)
            except Exception as error:
                self.logger.warning(f"Progress callback failed: {error}")

        hash_bytes, hash_b64 = self._resolve_hash(file_path, hash_value, progress, file_progress_id, report, run_stats)

        if not force_upload:
            report("checking")
            progress.update(task_id=file_progress_id, description=f"Checking: {file_path.name}")
            if remote_media_key := self.api.find_remote_media_by_hash(hash_bytes):
                report("skipped", file_size)
                if delete_from_host:
                    delete_from_host_file("skipped", remote_media_key)
                return {file_path.absolute().as_posix(): remote_media_key}, "skipped", file_size

        upload_token = self.api.get_upload_token(hash_b64, file_size)
        progress.reset(task_id=file_progress_id)
        progress.update(task_id=file_progress_id, description=f"Uploading: {file_path.name}")
        with progress.open(file_path, "rb", task_id=file_progress_id) as file:
            report("uploading")
            reader = _ProgressReader(file, file_size, lambda completed, _total: report("uploading", completed), rate_limiter=rate_limiter)
            upload_response = self.api.upload_file(file=reader, upload_token=upload_token)
        report("finalizing", file_size)
        progress.update(task_id=file_progress_id, description=f"Finalizing Upload: {file_path.name}")
        last_modified_timestamp = int(file_path.stat().st_mtime)
        model = "Pixel XL"
        quality = "original"
        if saver:
            quality = "saver"
            model = "Pixel 2"
        if use_quota:
            model = "Pixel 8"
        media_key = self.api.commit_upload(
            upload_response_decoded=upload_response,
            file_name=effective_filename,
            sha1_hash=hash_bytes,
            upload_timestamp=last_modified_timestamp,
            model=model,
            quality=quality,
        )

        # Record the uploaded file in local remote_media cache database
        try:
            mimetype, _ = mimetypes.guess_type(file_path)
            is_video = mimetype and mimetype.startswith("video/")
            item_type = 2 if is_video else 1

            new_item = MediaItem(
                media_key=media_key,
                file_name=effective_filename,
                dedup_key="",
                is_canonical=True,
                type=item_type,
                caption="",
                collection_id="",
                size_bytes=file_size,
                quota_charged_bytes=0,
                origin="",
                content_version=1,
                utc_timestamp=last_modified_timestamp,
                server_creation_timestamp=last_modified_timestamp,
            )
            with Storage(self.db_path) as storage:
                storage.update([new_item])
        except Exception as db_err:
            self.logger.debug(f"Failed to record uploaded media in database cache: {db_err}")

        # Delete file immediately after successful upload if requested
        if delete_from_host:
            delete_from_host_file("done", media_key)

        report("complete", file_size)
        return {file_path.absolute().as_posix(): media_key}, "uploaded", file_size

    @staticmethod
    def _add_raw_mimetypes() -> None:
        """
        Extends Python mimetype library with RAW photo file extensions.
        """
        raw_mime_types = {
            ".arw": "image/x-sony-arw",
            ".cr2": "image/x-canon-cr2",
            ".crw": "image/x-canon-crw",
            ".dcr": "image/x-kodak-dcr",
            # '.dng': 'image/x-adobe-dng', # two of my test dng files were rejected by Google Photos API
            ".erf": "image/x-epson-erf",
            ".k25": "image/x-kodak-k25",
            ".kdc": "image/x-kodak-kdc",
            ".mrw": "image/x-minolta-mrw",
            ".nef": "image/x-nikon-nef",
            ".orf": "image/x-olympus-orf",
            ".pef": "image/x-pentax-pef",
            ".raf": "image/x-fuji-raf",
            ".raw": "image/x-panasonic-raw",
            ".sr2": "image/x-sony-sr2",
            ".srf": "image/x-sony-srf",
            ".x3f": "image/x-sigma-x3f",
        }

        for extension, mime_type in raw_mime_types.items():
            mimetypes.add_type(mime_type, extension)

    def get_media_key_by_hash(self, sha1_hash: bytes | str) -> str | None:
        """
        Get a Google Photos media key by media's hash.

        Args:
            sha1_hash: The file's SHA-1 hash, represented as bytes, a hexadecimal string,
                    or a Base64-encoded string.

        Returns:
            str | None: The Google Photos media key if found, otherwise None.
        """
        hash_bytes, _ = convert_sha1_hash(sha1_hash)
        return self.api.find_remote_media_by_hash(
            hash_bytes,
        )

    def _handle_album_creation(self, results: dict[str, str], album_name: str, show_progress: bool) -> None:
        """
        Handle album creation based on the provided album_name.

        Args:
            results: Dictionary mapping file paths to their Google Photos media keys.
            album_name: Name of album to create. "AUTO" creates albums based on parent directories.
            show_progress: Whether to display progress in the console.
        """
        if album_name != "AUTO":
            # Add all media keys to the specified album
            media_keys = list(results.values())
            self.add_to_album(media_keys, album_name, show_progress=show_progress)
            return

        # Group media keys by the full path of their parent directory
        media_keys_by_album = {}
        for file_path, media_key in results.items():
            parent_dir = Path(file_path).parent.resolve().as_posix()
            if parent_dir not in media_keys_by_album:
                media_keys_by_album[parent_dir] = []
            media_keys_by_album[parent_dir].append(media_key)

        for parent_dir, media_keys in media_keys_by_album.items():
            album_name_from_path = Path(parent_dir).name  # Use the directory name as the album name
            self.add_to_album(media_keys, album_name_from_path, show_progress=show_progress)

    @staticmethod
    def _filter_files(expression: str, filter_exclude: bool, filter_regex: bool, filter_ignore_case: bool, filter_path: bool, paths: list[Path]) -> list[Path]:
        """
        Filter a list of Path objects based on a filter expression.

        Args:
            expression: The filter expression to match against.
            filter_exclude: If True, exclude matching files.
            filter_regex: If True, treat expression as regex.
            filter_ignore_case: If True, perform case-insensitive matching.
            filter_path: If True, check full path instead of just filename.
            paths: List of Path objects to filter.

        Returns:
            list[Path]: Filtered list of Path objects.
        """
        filtered_paths = []

        for path in paths:
            text_to_check = str(path) if filter_path else str(path.name)

            if filter_regex:
                flags = re.IGNORECASE if filter_ignore_case else 0
                matches = bool(re.search(expression, text_to_check, flags))
            else:
                matches = expression.lower() in text_to_check.lower() if filter_ignore_case else expression in text_to_check

            if (matches and not filter_exclude) or (not matches and filter_exclude):
                filtered_paths.append(path)

        return filtered_paths

    def upload(
        self,
        target: str | Path | Sequence[str | Path] | TargetMapping,
        album_name: str | None = None,
        album_id: str | None = None,
        use_quota: bool = False,
        saver: bool = False,
        recursive: bool = False,
        show_progress: bool = False,
        threads: int = 1,
        force_upload: bool = False,
        delete_from_host: bool = False,
        filter_exp: str = "",
        filter_exclude: bool = False,
        filter_regex: bool = False,
        filter_ignore_case: bool = False,
        filter_path: bool = False,
        skip_existing_filenames: bool = False,
        progress_callback: ProgressCallback | None = None,
        limit_rate: str | int | None = None,
        network_wait: float = DEFAULT_NETWORK_WAIT,
        journal: bool = True,
    ) -> dict[str, str]:
        """
        Upload one or more files or directories to Google Photos.

        Args:
            target: A file path, directory path, a sequence of such paths, or a mapping of file paths
                to their upload options. Upload options can be:
                - A SHA-1 hash (bytes, hex string, or Base64 string)
                - None (hash will be calculated)
                - An UploadOptions dict with 'hash' and/or 'filename' keys

                Example with custom filename:
                    {Path("/path/to/file.jpg"): {"hash": None, "filename": "custom_name.jpg"}}

            album_name:
                If provided, the uploaded media will be added to a new album.
                If set to "AUTO", albums will be created based on the immediate parent directory of each file.

                "AUTO" Example:
                    - When uploading '/foo':
                        - '/foo/image1.jpg' will be placed in a 'foo' album.
                        - '/foo/bar/image2.jpg' will be placed in a 'bar' album.
                        - '/foo/bar/foo/image3.jpg' will be placed in a 'foo' album, distinct from the first 'foo' album.

                Defaults to None.
            album_id:
                If provided, the uploaded media will be added to the existing album with this media key,
                instead of creating a new one. Mutually exclusive with `album_name`.

                Defaults to None.
            use_quota: Uploaded files will count against your Google Photos storage quota. Defaults to False.
            saver: Upload files in storage saver quality. Defaults to False.
            recursive: Whether to recursively search for media files in subdirectories.
                                Only applies when uploading directories. Defaults to False.
            show_progress: Whether to display upload progress in the console. Defaults to False.
            threads: Number of concurrent upload threads for multiple files. Defaults to 1.
            force_upload: Whether to upload files even if they're already present in
                                Google Photos (based on hash). Defaults to False.
            delete_from_host: Whether to delete each file immediately after its individual upload completes.
                                    Defaults to False.
            filter_exp: The filter expression to match against filenames or paths.
            filter_exclude: If True, exclude files matching the filter.
            filter_regex: If True, treat the expression as a regular expression.
            filter_ignore_case: If True, perform case-insensitive matching.
            filter_path: If True, check for matches in the full path instead of just the filename.
            skip_existing_filenames: If True, syncs cache first and skips duplicate filenames.
            progress_callback: Optional callback receiving versioned upload progress events.
            limit_rate: Cap on the total upload speed across all threads, as bytes per second or a size
                such as "500K" or "2M". None means no limit.
            network_wait: When the connection drops, wait up to this many seconds for it to return and
                retry the file instead of failing it. 0 disables waiting. Defaults to 30 minutes.
            journal: Record the run in an upload journal so `resume_upload()` can continue it if it is
                interrupted or some files fail. Defaults to True.

        Returns:
            dict[str, str]: A dictionary mapping absolute file paths to their Google Photos media keys.
                            Example: {
                                "/path/to/photo1.jpg": "media_key_123",
                                "/path/to/photo2.jpg": "media_key_456"
                            }

        Raises:
            TypeError: If `target` is not a file path, directory path, or a sequence of such paths.
            ValueError: If no valid media files are found to upload, or if both `album_name` and `album_id` are given.
        """
        if album_name and album_id:
            raise ValueError("`album_name` and `album_id` are mutually exclusive.")
        rate_limit = parse_rate(limit_rate)

        if skip_existing_filenames:
            self.logger.info("Synchronizing local media cache from Google Photos...")
            self.update_cache(show_progress=show_progress)

        path_hash_pairs = self._handle_target_input(
            target,
            recursive,
            filter_exp,
            filter_exclude,
            filter_regex,
            filter_ignore_case,
            filter_path,
        )

        options = {
            "album_name": album_name,
            "album_id": album_id,
            "use_quota": use_quota,
            "saver": saver,
            "force_upload": force_upload,
            "delete_from_host": delete_from_host,
            "skip_existing_filenames": skip_existing_filenames,
            "network_wait": network_wait,
        }
        upload_journal = None
        if journal:
            items = {Path(path): (dict(value) if isinstance(value, dict) else {"hash": value}) for path, value in path_hash_pairs.items()}
            try:
                upload_journal = UploadJournal.create(self.journal_path, items, options)
            except OSError as error:
                self.logger.warning(f"Could not write the upload journal ({error}). This run cannot be resumed with `gpmc --resume`.")

        return self._run_upload(
            path_hash_pairs,
            options,
            journal=upload_journal,
            threads=threads,
            show_progress=show_progress,
            progress_callback=progress_callback,
            rate_limit=rate_limit,
            network_wait=network_wait,
        )

    def resume_upload(
        self,
        show_progress: bool = False,
        threads: int = 1,
        progress_callback: ProgressCallback | None = None,
        limit_rate: str | int | None = None,
        network_wait: float | None = None,
    ) -> dict[str, str]:
        """
        Continue the last upload run that did not finish (stopped, crashed, lost its connection, or had failed files).

        Pending and failed files are uploaded again with the options of the original run, then the
        album step runs if it had not finished. Files already in Google Photos are skipped by the hash check.

        Args:
            show_progress: Whether to display upload progress in the console.
            threads: Number of concurrent upload threads.
            progress_callback: Optional callback receiving versioned upload progress events.
            limit_rate: Cap on the total upload speed, e.g. "2M" or bytes per second.
            network_wait: Seconds to wait for a lost connection to return before failing a file. 0 disables waiting.
                None uses the value of the original run.

        Returns:
            dict[str, str]: Every file of the original run that reached Google Photos, mapped to its media key.

        Raises:
            ValueError: If there is no unfinished upload to resume.
        """
        upload_journal = UploadJournal.load(self.journal_path)
        if upload_journal is None or upload_journal.is_complete():
            raise ValueError("There is no unfinished upload to resume.")

        path_hash_pairs: dict[Path, UploadOptions] = {}
        for path_str, item in upload_journal.unfinished().items():
            path = Path(path_str)
            if not path.is_file():
                self.logger.warning(f"{path} no longer exists, skipping it")
                upload_journal.mark(path, "skipped", error="File no longer exists")
                continue
            path_hash_pairs[path] = {"hash": item.get("hash"), "filename": item.get("filename")}

        counts = upload_journal.counts()
        self.logger.info(f"Resuming upload: {len(path_hash_pairs)} files left, {counts['done'] + counts['skipped']} already finished")
        return self._run_upload(
            path_hash_pairs,
            upload_journal.options,
            journal=upload_journal,
            threads=threads,
            show_progress=show_progress,
            progress_callback=progress_callback,
            rate_limit=parse_rate(limit_rate),
            network_wait=upload_journal.options.get("network_wait", DEFAULT_NETWORK_WAIT) if network_wait is None else network_wait,
        )

    def pending_upload(self) -> dict[str, int] | None:
        """
        Describe the unfinished upload run that `resume_upload()` would continue.

        Returns:
            dict[str, int] | None: Item counts by status (pending, done, skipped, failed), or None if there is nothing to resume.
        """
        upload_journal = UploadJournal.load(self.journal_path)
        if upload_journal is None or upload_journal.is_complete():
            return None
        return upload_journal.counts()

    def upload_stats(self) -> dict[str, Any]:
        """All-time upload totals for this account: runs, files and bytes uploaded, skipped and failed files, time spent uploading."""
        return UploadStatsStore(self.stats_path).load()

    def _run_upload(
        self,
        path_hash_pairs: TargetMapping,
        options: dict[str, Any],
        journal: UploadJournal | None,
        threads: int,
        show_progress: bool,
        progress_callback: ProgressCallback | None,
        rate_limit: int | None,
        network_wait: float,
    ) -> dict[str, str]:
        """Upload, add to albums, and keep the journal, hash cache and statistics up to date."""
        run_stats = UploadRunStats()
        self.last_run_stats = run_stats
        try:
            results = self._upload_concurrently(
                path_hash_pairs,
                threads=threads,
                show_progress=show_progress,
                force_upload=options.get("force_upload", False),
                use_quota=options.get("use_quota", False),
                saver=options.get("saver", False),
                delete_from_host=options.get("delete_from_host", False),
                skip_existing_filenames=options.get("skip_existing_filenames", False),
                progress_callback=progress_callback,
                run_stats=run_stats,
                journal=journal,
                rate_limiter=RateLimiter(rate_limit) if rate_limit else None,
                network_wait=network_wait,
            )
        finally:
            run_stats.finish()
            if self.hash_cache is not None:
                self.hash_cache.save()
            if journal:
                journal.save(force=True)
            UploadStatsStore(self.stats_path).add_run(run_stats)
            self.logger.info(summarize_run(run_stats))

        if journal:
            # Include files finished by an earlier, interrupted attempt of this run
            results = journal.media_keys() | results

        album_name = options.get("album_name")
        album_id = options.get("album_id")
        if journal and (album_name or album_id):
            self._journaled_album_step(journal, album_name, album_id, show_progress)
        elif results and album_id:
            self.add_to_existing_album(list(results.values()), album_id, show_progress)
        elif results and album_name:
            self._handle_album_creation(results, album_name, show_progress)

        if journal:
            if journal.is_complete():
                journal.remove()
            else:
                counts = journal.counts()
                self.logger.warning(f"{counts['failed']} files failed and {counts['pending']} were not attempted. Run `gpmc --resume` to retry them.")

        return results

    def _journaled_album_step(self, journal: UploadJournal, album_name: str | None, album_id: str | None, show_progress: bool) -> None:
        """
        Add every uploaded file of a journaled run to its album, saving progress after each batch.

        Created albums are remembered in the journal, so a resumed run appends to them instead of
        creating new ones, and files recovered by a resume join the same album.
        """
        pending = journal.album_pending()
        groups: dict[str, list[str]] = {}
        for path in sorted(pending):
            group = album_id or (Path(path).parent.resolve().as_posix() if album_name == "AUTO" else album_name)
            groups.setdefault(group, []).append(path)

        progress = self._album_progress()
        context = (show_progress and Live(progress)) or nullcontext()
        with context:
            for group, paths in groups.items():
                name = Path(group).name if album_name == "AUTO" else album_name
                task = progress.add_task(f"[bold yellow]Adding items to album[/bold yellow] [cyan]{album_id or name}[/cyan]:", total=len(paths))
                for i in range(0, len(paths), ALBUM_BATCH_SIZE):
                    batch = paths[i : i + ALBUM_BATCH_SIZE]
                    keys = [pending[path] for path in batch]
                    if album_id:
                        self.api.add_media_to_album(album_media_key=album_id, media_keys=keys)
                        journal.mark_in_album(batch, group, album_id)
                    else:
                        albums = journal.albums(group)
                        if albums and albums[-1][1] + len(batch) <= ALBUM_ITEM_LIMIT:
                            self.api.add_media_to_album(album_media_key=albums[-1][0], media_keys=keys)
                            journal.mark_in_album(batch, group, albums[-1][0])
                        else:
                            # The first album keeps the plain name; albums past the item limit get a number
                            current_name = f"{name} {len(albums) + 1}" if albums else name
                            album_key = self.api.create_album(album_name=current_name, media_keys=keys)
                            journal.mark_in_album(batch, group, album_key, new_album=True)
                    progress.update(task, advance=len(batch))
        journal.update_album_done()

    def dry_run(
        self,
        target: str | Path | Sequence[str | Path] | TargetMapping,
        recursive: bool = False,
        threads: int = 1,
        show_progress: bool = False,
        force_upload: bool = False,
        filter_exp: str = "",
        filter_exclude: bool = False,
        filter_regex: bool = False,
        filter_ignore_case: bool = False,
        filter_path: bool = False,
    ) -> dict[str, Any]:
        """
        Report which files an upload would send and which are already in Google Photos, without uploading anything.

        Files are selected and filtered exactly like `upload()` and hashed through the hash cache.

        Returns:
            dict: {
                "entries": [{"path": str, "size": int, "uploaded": bool, "media_key": str | None}, ...],
                "uploaded_count": int, "uploaded_bytes": int,  # already in Google Photos
                "upload_count": int, "upload_bytes": int,      # would be uploaded
            }
        """
        path_hash_pairs = self._handle_target_input(target, recursive, filter_exp, filter_exclude, filter_regex, filter_ignore_case, filter_path)
        progress = Progress(
            TextColumn("[bold yellow]Checking files:"),
            SpinnerColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TextColumn("{task.description}"),
        )
        hash_progress = Progress(DownloadColumn(), TaskProgressColumn(), TextColumn("{task.description}"))
        context = (show_progress and Live(Group(hash_progress, progress))) or nullcontext()

        def check(path: Path, value: Any) -> dict[str, Any]:
            hash_value = value.get("hash") if isinstance(value, dict) else value
            task_id = hash_progress.add_task(description="")
            try:
                hash_bytes, _ = self._resolve_hash(path, hash_value, hash_progress, task_id, lambda *_: None, None)
            finally:
                hash_progress.update(task_id, visible=False)
            media_key = None if force_upload else self.api.find_remote_media_by_hash(hash_bytes)
            return {"path": path.absolute().as_posix(), "size": path.stat().st_size, "uploaded": bool(media_key), "media_key": media_key}

        entries = []
        task = progress.add_task("", total=len(path_hash_pairs))
        try:
            with context, ThreadPoolExecutor(max_workers=threads) as executor:
                futures = [executor.submit(check, Path(path), value) for path, value in path_hash_pairs.items()]
                for future in as_completed(futures):
                    entries.append(future.result())
                    progress.advance(task)
        finally:
            if self.hash_cache is not None:
                self.hash_cache.save()

        entries.sort(key=lambda entry: entry["path"])
        uploaded = [entry for entry in entries if entry["uploaded"]]
        to_upload = [entry for entry in entries if not entry["uploaded"]]
        return {
            "entries": entries,
            "uploaded_count": len(uploaded),
            "uploaded_bytes": sum(entry["size"] for entry in uploaded),
            "upload_count": len(to_upload),
            "upload_bytes": sum(entry["size"] for entry in to_upload),
        }

    def _handle_target_input(
        self,
        target: str | Path | Sequence[str | Path] | TargetMapping,
        recursive: bool,
        filter_exp: str,
        filter_exclude: bool,
        filter_regex: bool,
        filter_ignore_case: bool,
        filter_path: bool,
    ) -> TargetMapping:
        """
        Process and validate the upload target input into a consistent path-hash mapping.

        Args:
            target: A file path, directory path, sequence of paths, or mapping of paths to hashes.
            recursive: Whether to search directories recursively for media files.
            filter_exp: The filter expression to match against filenames or paths.
            filter_exclude: If True, exclude files matching the filter.
            filter_regex: If True, treat the expression as a regular expression.
            filter_ignore_case: If True, perform case-insensitive matching.
            filter_path: If True, check for matches in the full path instead of just the filename.

        Returns:
            TargetMapping: A dictionary mapping file paths to their SHA-1 hashes.
                                    Files without precomputed hashes will have empty bytes (b"").

        Raises:
            TypeError: If `target` is not a valid path, sequence of paths, or path-to-hash mapping.
            ValueError: If no valid media files are found or if filtering leaves no files to upload.
        """
        path_hash_pairs: TargetMapping = {}
        if isinstance(target, (str, Path)):
            target = [target]

        if isinstance(target, Sequence) and all(isinstance(p, (str, Path)) for p in target):
            # Expand all paths to a flat list of files
            files_to_upload = [file for path in target for file in self._search_for_media_files(path, recursive=recursive)]

            if not files_to_upload:
                raise ValueError("No valid media files found to upload.")

            if filter_exp:
                files_to_upload = self._filter_files(filter_exp, filter_exclude, filter_regex, filter_ignore_case, filter_path, files_to_upload)

            if not files_to_upload:
                raise ValueError("No media files left after filtering.")

            for path in files_to_upload:
                path_hash_pairs[path] = None  # empty hash values to be calculated later

        elif isinstance(target, dict) and all(isinstance(k, Path) and isinstance(v, (bytes, str, dict, type(None))) for k, v in target.items()):
            path_hash_pairs = target
        else:
            raise TypeError("`target` must be a file path, a directory path, or a sequence of such paths.")

        return path_hash_pairs

    def _search_for_media_files(self, path: str | Path, recursive: bool) -> list[Path]:
        """
        Search for valid media files in the specified path.

        Args:
            path: File or directory path to search for media files.
            recursive: Whether to search subdirectories recursively. Only applies
                             when path is a directory.

        Returns:
            list[Path]: List of Path objects pointing to valid media files.

        Raises:
            ValueError: If the path is invalid, or if no valid media files are found,
                       or if a single file's mime type is not supported.
        """
        path = Path(path)

        if path.is_file():
            if any(mimetype_guess is not None and mimetype_guess.startswith(mimetype) for mimetype in self.valid_mimetypes if (mimetype_guess := mimetypes.guess_type(path)[0])):
                return [path]
            raise ValueError("File's mime type does not match image or video mime type.")

        if not path.is_dir():
            raise ValueError("Invalid path. Please provide a file or directory path.")

        files = []
        if recursive:
            for root, _, filenames in os.walk(path):
                for filename in filenames:
                    file_path = Path(root) / filename
                    files.append(file_path)
        else:
            files = [file for file in path.iterdir() if file.is_file()]

        if len(files) == 0:
            raise ValueError("No files in the directory.")

        media_files = [
            file
            for file in files
            if any(mimetype_guess is not None and mimetype_guess.startswith(mimetype) for mimetype in self.valid_mimetypes if (mimetype_guess := mimetypes.guess_type(file)[0]) is not None)
        ]

        if len(media_files) == 0:
            raise ValueError("No files in the directory matched image or video mime types")

        return media_files

    def _calculate_hash(self, file_path: Path, progress: Progress) -> tuple[Path, bytes]:
        hash_calc_progress_id = progress.add_task(description="Calculating hash")
        try:
            hash_bytes, _ = calculate_sha1_hash(file_path, progress, hash_calc_progress_id)
            return file_path, hash_bytes
        finally:
            progress.update(hash_calc_progress_id, visible=False)

    def _upload_concurrently(
        self,
        path_hash_pairs: TargetMapping,
        threads: int,
        show_progress: bool,
        force_upload: bool,
        use_quota: bool,
        saver: bool,
        delete_from_host: bool,
        skip_existing_filenames: bool = False,
        progress_callback: ProgressCallback | None = None,
        run_stats: UploadRunStats | None = None,
        journal: UploadJournal | None = None,
        rate_limiter: RateLimiter | None = None,
        network_wait: float = 0,
    ) -> dict[str, str]:
        """
        Upload files concurrently to Google Photos.

        Args:
            path_hash_pairs: Mapping of file paths to their upload options (hash and/or filename)
                or just hashes for backwards compatibility.
            threads: Number of concurrent upload threads.
            show_progress: Whether to display progress in console.
            force_upload: Upload even if file exists in Google Photos.
            use_quota: Count uploads against storage quota.
            saver: Upload in storage saver quality.
            delete_from_host: Delete each file immediately after successful upload.
            skip_existing_filenames: Skip uploading if filename exists in local cache DB.
            progress_callback: Optional callback receiving versioned upload progress events.
            run_stats: Counters of the current run.
            journal: Upload journal of the current run.
            rate_limiter: Shared limiter capping the total upload speed.
            network_wait: Seconds to wait for a lost connection before failing a file.

        Returns:
            dict[str, str]: Dictionary mapping file paths to media keys.

        Note:
            Failed uploads are logged but don't stop the overall process.
        """
        if skip_existing_filenames:
            # Collect all filenames from the current upload batch
            batch_filenames = set()
            for path, value in path_hash_pairs.items():
                filename = value.get("filename") if isinstance(value, dict) else None
                effective_filename = filename if filename else path.name
                batch_filenames.add(effective_filename)

            # Query database only for filenames present in the current batch (using index-only chunked IN queries)
            existing_filenames = set()
            try:
                batch_filenames_list = list(batch_filenames)
                chunk_size = 500
                with Storage(self.db_path) as storage:
                    for i in range(0, len(batch_filenames_list), chunk_size):
                        chunk = batch_filenames_list[i : i + chunk_size]
                        placeholders = ", ".join("?" * len(chunk))
                        query = f"SELECT file_name FROM remote_media WHERE file_name IN ({placeholders})"
                        cursor = storage.conn.execute(query, chunk)
                        existing_filenames.update(row[0] for row in cursor.fetchall())
            except Exception as e:
                self.logger.error(f"Failed to query existing filenames from cache database: {e}")
                raise

            seen_in_batch = set()
            filtered_pairs = {}
            for path, value in list(path_hash_pairs.items()):
                filename = value.get("filename") if isinstance(value, dict) else None
                effective_filename = filename if filename else path.name

                if effective_filename in existing_filenames or effective_filename in seen_in_batch:
                    self.logger.warning(f"Filename '{effective_filename}' already exists in destination. Skipping file: {path.name}")
                    self._log_failed_or_skipped(path.absolute().as_posix(), "SKIP", "Filename already exists in destination")
                    if journal:
                        journal.mark(path, "skipped", error="Filename already exists in destination")
                else:
                    seen_in_batch.add(effective_filename)
                    filtered_pairs[path] = value
            path_hash_pairs = filtered_pairs

        if not path_hash_pairs:
            return {}

        uploaded_files = {}
        overall_progress = Progress(
            TextColumn("[bold yellow]Files processed:"),
            SpinnerColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TextColumn("{task.description}"),
        )
        file_progress = Progress(
            DownloadColumn(),
            TaskProgressColumn(),
            TimeRemainingColumn(),
            TransferSpeedColumn(),
            TextColumn("{task.description}"),
        )
        upload_error_count = 0
        progress_group = Group(
            file_progress,
            overall_progress,
        )

        context = (show_progress and Live(progress_group)) or nullcontext()

        overall_task_id = overall_progress.add_task("Errors: 0", total=len(path_hash_pairs.keys()), visible=show_progress)
        with context, ThreadPoolExecutor(max_workers=threads) as executor:
            futures = {}
            for path, value in path_hash_pairs.items():
                # Handle both UploadOptions dict and legacy hash-only format
                if isinstance(value, dict):
                    hash_value = value.get("hash")
                    filename = value.get("filename")
                else:
                    hash_value = value
                    filename = None
                futures[
                    executor.submit(
                        self._upload_file,
                        path,
                        hash_value,
                        progress=file_progress,
                        force_upload=force_upload,
                        use_quota=use_quota,
                        saver=saver,
                        delete_from_host=delete_from_host,
                        filename=filename,
                        skip_existing_filenames=skip_existing_filenames,
                        progress_callback=progress_callback,
                        run_stats=run_stats,
                        journal=journal,
                        rate_limiter=rate_limiter,
                        network_wait=network_wait,
                    )
                ] = (path, value)
            for future in as_completed(futures):
                target = futures[future]
                try:
                    media_key_dict = future.result()
                    uploaded_files = uploaded_files | media_key_dict
                except Exception as e:
                    if progress_callback:
                        failed_path = Path(target[0])
                        try:
                            progress_callback(
                                {
                                    "version": 1,
                                    "type": "progress",
                                    "operation": "upload",
                                    "phase": "error",
                                    "path": failed_path.absolute().as_posix(),
                                    "filename": failed_path.name,
                                    "bytes_completed": 0,
                                    "bytes_total": failed_path.stat().st_size,
                                }
                            )
                        except Exception as error:
                            self.logger.warning(f"Progress callback failed: {error}")
                    self.logger.error(f"Error uploading file {target[0]}: {e}")
                    upload_error_count += 1
                    overall_progress.update(task_id=overall_task_id, description=f"[bold red] Errors: {upload_error_count}")
                finally:
                    overall_progress.advance(overall_task_id)
        return uploaded_files

    def move_to_trash(self, sha1_hashes: str | bytes | Sequence[str | bytes]) -> dict:
        """
        Move remote media files to trash.

        Args:
            sha1_hashes: Single SHA-1 hash or sequence of hashes to move to trash.

        Returns:
            dict: API response containing operation results.

        Raises:
            ValueError: If input hashes are invalid.
        """

        if isinstance(sha1_hashes, (str, bytes)):
            sha1_hashes = [sha1_hashes]

        try:
            # Convert all hashes to Base64 format
            hashes_b64 = [convert_sha1_hash(hash)[1] for hash in sha1_hashes]  # type: ignore
            dedup_keys = [utils.urlsafe_base64(hash) for hash in hashes_b64]
        except (TypeError, ValueError) as e:
            raise ValueError("Invalid SHA-1 hash format") from e

        # Process in batches of 500 to avoid API limits
        batch_size = 500
        response = {}
        for i in range(0, len(dedup_keys), batch_size):
            batch = dedup_keys[i : i + batch_size]
            batch_response = self.api.move_remote_media_to_trash(dedup_keys=batch)
            response.update(batch_response)  # Combine responses if needed

        return response

    def add_to_album(self, media_keys: Sequence[str], album_name: str, show_progress: bool) -> list[str]:
        """
        Add media items to one or more albums with the given name. If the total number of items exceeds the album limit,
        additional albums with numbered suffixes are created. The first album will also have a suffix if there are multiple albums.

        Args:
            media_keys: Media keys of the media items to be added to album.
            album_name: Album name.
            show_progress : Whether to display upload progress in the console.

        Returns:
            list[str]: Album media keys for all created albums.

        Raises:
            requests.HTTPError: If the API request fails.
            ValueError: If media_keys is empty.
        """
        album_keys = []
        album_counter = 1

        if len(media_keys) > ALBUM_ITEM_LIMIT:
            self.logger.warning(f"{len(media_keys)} items exceed the album limit of {ALBUM_ITEM_LIMIT}. They will be split into multiple albums.")

        progress = self._album_progress()
        task = progress.add_task(f"[bold yellow]Adding items to album[/bold yellow] [cyan]{album_name}[/cyan]:", total=len(media_keys))

        context = (show_progress and Live(progress)) or nullcontext()

        with context:
            for i in range(0, len(media_keys), ALBUM_ITEM_LIMIT):
                album_batch = media_keys[i : i + ALBUM_ITEM_LIMIT]
                # Add a suffix if media_keys will not fit into a single album
                current_album_name = f"{album_name} {album_counter}" if len(media_keys) > ALBUM_ITEM_LIMIT else album_name
                # Create the album with the first batch, then append the rest
                first_batch = album_batch[:ALBUM_BATCH_SIZE]
                current_album_key = self.api.create_album(album_name=current_album_name, media_keys=first_batch)
                album_keys.append(current_album_key)
                progress.update(task, advance=len(first_batch))
                self._add_media_batches(current_album_key, album_batch[ALBUM_BATCH_SIZE:], progress, task)
                album_counter += 1
        return album_keys

    def add_to_existing_album(self, media_keys: Sequence[str], album_id: str, show_progress: bool = False) -> str:
        """
        Add media items to an existing album, identified by its media key.

        Args:
            media_keys: Media keys of the media items to be added to album.
            album_id: Media key of the target album.
            show_progress: Whether to display progress in the console. Defaults to False.

        Returns:
            str: The album media key the items were added to.

        Raises:
            requests.HTTPError: If the API request fails.
        """
        if not media_keys:
            self.logger.warning(f"No media keys to add to album {album_id}, skipping.")
            return album_id

        if len(media_keys) > ALBUM_ITEM_LIMIT:
            self.logger.warning(f"{len(media_keys)} items exceed the album limit of {ALBUM_ITEM_LIMIT}. The api may reject items past the limit.")

        progress = self._album_progress()
        task = progress.add_task(f"[bold yellow]Adding items to album[/bold yellow] [cyan]{album_id}[/cyan]:", total=len(media_keys))

        context = (show_progress and Live(progress)) or nullcontext()

        with context:
            self._add_media_batches(album_id, media_keys, progress, task)
        return album_id

    @staticmethod
    def _album_progress() -> Progress:
        """Build the progress bar used by the album methods."""
        return Progress(
            TextColumn("{task.description}"),
            SpinnerColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
        )

    def _add_media_batches(self, album_media_key: str, media_keys: Sequence[str], progress: Progress, task: TaskID) -> None:
        """Add media keys to an existing album in api sized batches, advancing the given progress task."""
        for i in range(0, len(media_keys), ALBUM_BATCH_SIZE):
            batch = media_keys[i : i + ALBUM_BATCH_SIZE]
            self.api.add_media_to_album(album_media_key=album_media_key, media_keys=batch)
            progress.update(task, advance=len(batch))

    def update_cache(self, show_progress: bool = True, max_sync_cycles: int = 10):
        """
        Incrementally update local library cache.

        This implements the sync logic reverse engineered from the Google Photos app:
        1. Initial sync: Full library download with pagination (resume_token)
        2. Delta sync: Incremental updates using sync_token with cycle detection

        Args:
            show_progress: Whether to display progress in console.
            max_sync_cycles: Maximum sync cycles for delta sync (prevents infinite loops).
                            Based on Google Photos app's sync cycle detection logic.
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        progress = Progress(
            TextColumn("{task.description}"),
            SpinnerColumn(),
            "Updates: [green]{task.fields[updated]:>8}[/green]",
            "Deletions: [red]{task.fields[deleted]:>8}[/red]",
            "Pages: [cyan]{task.fields[pages]:>6}[/cyan]",
        )
        task_id = progress.add_task(
            "[bold magenta]Updating local cache[/bold magenta]:",
            updated=0,
            deleted=0,
            pages=0,
        )
        context = (show_progress and Live(progress)) or nullcontext()

        with context:
            # Get saved state tokens
            with Storage(self.db_path) as storage:
                init_state = storage.get_init_state()

            if not init_state:
                self.logger.info("Cache Initiation")
                self._cache_init(progress, task_id)
                with Storage(self.db_path) as storage:
                    storage.set_init_state(1)
            self.logger.info("Cache Update")
            self._cache_update(progress, task_id, max_sync_cycles)

    def _cache_update(self, progress, task_id, max_sync_cycles: int = 10):
        """
        Perform delta sync to update the cache with changes since last sync.

        Args:
            progress: Rich Progress object for tracking.
            task_id: ID of the progress task.
            max_sync_cycles: Maximum number of sync cycles to prevent infinite loops.
                             Based on Google Photos app behavior that detects when
                             sync_token doesn't change between iterations.
        """
        sync_cycle_count = 0
        previous_sync_token = None

        while sync_cycle_count < max_sync_cycles:
            with Storage(self.db_path) as storage:
                sync_token, _ = storage.get_sync_tokens()

            # Infinite sync cycle detection (from Google Photos app logic):
            # If shouldTriggerNextSync is true but sync token hasn't changed,
            # stop to avoid infinite sync loop
            if previous_sync_token and sync_token == previous_sync_token:
                self.logger.warning(f"Sync token unchanged after {sync_cycle_count} cycles. Stopping to avoid infinite sync loop.")
                raise SyncCycleError(f"Sync token unchanged after {sync_cycle_count} cycles. sync_token={sync_token[:50]}...")

            response = self.api.get_library_state(sync_token)
            next_sync_token, next_resume_token, remote_media, media_keys_to_delete = parse_db_update(response)

            with Storage(self.db_path) as storage:
                storage.update_sync_tokens(next_sync_token, next_resume_token)
                storage.update(remote_media)
                storage.delete(media_keys_to_delete)

            task = progress.tasks[int(task_id)]
            progress.update(
                task_id,
                updated=task.fields["updated"] + len(remote_media),
                deleted=task.fields["deleted"] + len(media_keys_to_delete),
            )

            # Process remaining pages for this sync cycle
            if next_resume_token:
                self._process_pages(progress, task_id, sync_token, next_resume_token)

            # Check if we need another sync cycle
            # Google Photos app triggers next sync when server indicates more data
            should_continue = self._should_trigger_next_sync(response)
            if not should_continue:
                break

            previous_sync_token = sync_token
            sync_cycle_count += 1
            self.logger.debug(f"Triggering sync cycle {sync_cycle_count + 1}")

    def _should_trigger_next_sync(self, response: dict) -> bool:
        """
        Determine if another sync cycle should be triggered.

        Based on Google Photos app behavior, this checks if the server
        indicates there's more data to sync.

        Args:
            response: The sync response from the API.

        Returns:
            bool: True if another sync should be triggered.
        """
        # Check for the continuation indicator in the response
        # Field 1.7 typically indicates if sync should continue (value 2 = continue)
        try:
            trigger_value = response.get("1", {}).get("7", 0)
            return trigger_value == 2
        except (KeyError, TypeError):
            return False

    def _cache_init(self, progress, task_id):
        """
        Perform initial sync to populate the cache with the full library.

        Based on Google Photos app behavior:
        - Initial sync fetches the complete library state
        - Uses resume_token for pagination
        - Sets sync_token upon completion for future delta syncs

        Args:
            progress: Rich Progress object for tracking.
            task_id: ID of the progress task.
        """
        with Storage(self.db_path) as storage:
            sync_token, resume_token = storage.get_sync_tokens()

        # Resume incomplete initial sync if there's a pending resume token
        if resume_token:
            self.logger.info("Resuming incomplete initial sync")
            self._process_pages_init(progress, task_id, resume_token)

        response = self.api.get_library_state(sync_token)
        sync_token, resume_token, remote_media, _ = parse_db_update(response)

        with Storage(self.db_path) as storage:
            storage.update_sync_tokens(sync_token, resume_token)
            storage.update(remote_media)

        task = progress.tasks[int(task_id)]
        progress.update(
            task_id,
            updated=task.fields["updated"] + len(remote_media),
            pages=task.fields["pages"] + 1,
        )

        self.logger.debug(f"Initial sync first page: {len(remote_media)} items")

        if resume_token:
            self._process_pages_init(progress, task_id, resume_token)

    def _process_pages_init(self, progress: Progress, task_id: TaskID, resume_token: str):
        """
        Process paginated results during initial sync.

        Based on Google Photos app behavior:
        - Initial sync uses resume_token for pagination
        - No sync_token is required during initial sync
        - Pages are fetched until resume_token is empty

        Args:
            progress: Rich Progress object for tracking.
            task_id: ID of the progress task.
            resume_token: Resume token for fetching next page of results.
        """
        next_resume_token: str | None = resume_token
        page_count = 0
        while True:
            response = self.api.get_library_page_init(next_resume_token)
            _, next_resume_token, remote_media, media_keys_to_delete = parse_db_update(response)
            page_count += 1

            with Storage(self.db_path) as storage:
                storage.update_sync_tokens(resume_token=next_resume_token)
                storage.update(remote_media)
                storage.delete(media_keys_to_delete)

            task = progress.tasks[int(task_id)]
            progress.update(
                task_id,
                updated=task.fields["updated"] + len(remote_media),
                deleted=task.fields["deleted"] + len(media_keys_to_delete),
                pages=task.fields["pages"] + 1,
            )

            self.logger.debug(f"Initial sync page {page_count}: {len(remote_media)} items")

            if not next_resume_token:
                break

    def _process_pages(self, progress: Progress, task_id: TaskID, sync_token: str, resume_token: str):
        """
        Process paginated results during delta sync.

        Based on Google Photos app behavior:
        - Delta sync uses both sync_token and resume_token
        - sync_token identifies the sync context
        - resume_token is used for pagination within that sync cycle
        - Pages are fetched until resume_token is empty

        Args:
            progress: Rich Progress object for tracking.
            task_id: ID of the progress task.
            sync_token: Current sync token for the delta sync context.
            resume_token: Resume token for fetching next page of results.
        """
        next_resume_token: str | None = resume_token
        page_count = 0
        while True:
            response = self.api.get_library_page(next_resume_token, sync_token)
            _, next_resume_token, remote_media, media_keys_to_delete = parse_db_update(response)
            page_count += 1

            with Storage(self.db_path) as storage:
                storage.update_sync_tokens(resume_token=next_resume_token)
                storage.update(remote_media)
                storage.delete(media_keys_to_delete)

            task = progress.tasks[int(task_id)]
            progress.update(
                task_id,
                updated=task.fields["updated"] + len(remote_media),
                deleted=task.fields["deleted"] + len(media_keys_to_delete),
                pages=task.fields["pages"] + 1,
            )

            self.logger.debug(f"Delta sync page {page_count}: {len(remote_media)} items, {len(media_keys_to_delete)} deletions")

            if not next_resume_token:
                break
