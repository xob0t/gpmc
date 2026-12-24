import argparse
import json
import sys
import threading
from pprint import pp

from rich.console import Console

from .api import DEFAULT_TIMEOUT
from .client import Client


def _escape_search_field(value: str) -> str:
    """Escape field separators in search output while preserving ordinary filenames."""
    return value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def main():
    parser = argparse.ArgumentParser(description="Google Photos mobile client.", formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("path", type=str, nargs="?", help="Path to the file or directory to upload.")
    parser.add_argument("--auth_data", type=str, help="Google auth data for authentication. If not provided, `GP_AUTH_DATA` env variable will be used.")
    album_group = parser.add_mutually_exclusive_group()
    album_group.add_argument(
        "--album",
        type=str,
        help=(
            "Add uploaded media to an album with given name. If set to 'AUTO', albums will be created based on the immediate parent directory of each file.\n"
            "Example for using 'AUTO':\n"
            "When uploading '/foo':\n"
            "'/foo/image1.jpg' goes to 'foo'\n"
            "'/foo/bar/image2.jpg' goes to 'bar'\n"
            "'/foo/bar/foo/image3.jpg' goes to 'foo' (distinct from the first 'foo' album)\n"
        ),
    )
    album_group.add_argument("--album-id", type=str, help="Add uploaded media to an existing album by its id (album media key). Cannot be combined with --album.")
    parser.add_argument("--proxy", type=str, help="Proxy to use. Format: `protocol://username:password@host:port`")
    parser.add_argument("--progress", action="store_true", help="Display upload and cache sync progress.")
    parser.add_argument("--json-progress", action="store_true", help="Emit versioned NDJSON progress events to stderr.")
    parser.add_argument("--recursive", action="store_true", help="Scan the directory recursively.")
    parser.add_argument("--threads", type=int, default=1, help="Number of threads to run uploads with. Defaults to 1.")
    parser.add_argument("--force-upload", action="store_true", help="Upload files regardless of their presence in Google Photos (determined by hash).")
    parser.add_argument("--delete-from-host", action="store_true", help="Delete each file immediately after its individual upload completes.")
    parser.add_argument("--use-quota", action="store_true", help="Uploaded files will count against your Google Photos storage quota.")
    parser.add_argument("--saver", action="store_true", help="Upload files in storage saver quality.")
    parser.add_argument("--timeout", type=int, default=30, help=f"Requests timeout, seconds. Defaults to {DEFAULT_TIMEOUT}.")
    parser.add_argument("--skip-existing-filenames", action="store_true", help="Synchronize cache and skip uploading files with duplicate filenames.")
    parser.add_argument("--sync-cache", action="store_true", help="Fetch all remote media filenames into the local sqlite cache and exit (or continue with --search).")
    parser.add_argument("--search", type=str, help="Search cached remote filenames (case-insensitive substring) and print file_name and media_key.")
    parser.add_argument("--search-limit", type=int, default=50, help="Maximum number of search results. Defaults to 50.")
    parser.add_argument("--log-level", type=str, default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], help="Set the logging level (default: INFO)")

    filter_group = parser.add_argument_group("File Filter Options")
    filter_group.add_argument("--filter", type=str, help="Filter expression.")
    filter_group.add_argument("--exclude", action="store_true", help="Exclude files matching the filter.")
    filter_group.add_argument("--regex", action="store_true", help="Use regex for filtering.")
    filter_group.add_argument("--ignore-case", action="store_true", help="Perform case-insensitive matching.")
    filter_group.add_argument("--match-path", action="store_true", help="Check for matches in the path, not just the filename.")

    args = parser.parse_args()

    progress_lock = threading.Lock()

    def emit_json_progress(event):
        with progress_lock:
            print(json.dumps(event, separators=(",", ":")), file=sys.stderr, flush=True)

    if (args.exclude or args.regex or args.ignore_case or args.match_path) and not args.filter:
        parser.error("--filter is required when using any of --exclude, --regex, --ignore-case, or --match-path")

    if args.search is not None and not args.search:
        parser.error("--search query cannot be empty")
    if not args.path and not args.sync_cache and args.search is None:
        parser.error("path is required unless --sync-cache or --search is used")
    if args.path and (args.sync_cache or args.search is not None):
        parser.error("path cannot be combined with --sync-cache or --search")

    client = Client(
        auth_data=args.auth_data,
        timeout=args.timeout,
        log_level=args.log_level,
        proxy=args.proxy,
    )
    if args.sync_cache:
        client.update_cache(show_progress=True, console=Console(stderr=True))
        if args.search is None:
            return
    if args.search is not None:
        for file_name, media_key in client.search_cache(args.search, limit=args.search_limit):
            print(f"{_escape_search_field(file_name)}\t{media_key}")
        return
    output = client.upload(
        target=args.path,
        album_name=args.album,
        album_id=args.album_id,
        use_quota=args.use_quota,
        saver=args.saver,
        show_progress=args.progress,
        recursive=args.recursive,
        threads=args.threads,
        force_upload=args.force_upload,
        delete_from_host=args.delete_from_host,
        filter_exp=args.filter,
        filter_exclude=args.exclude,
        filter_regex=args.regex,
        filter_ignore_case=args.ignore_case,
        filter_path=args.match_path,
        skip_existing_filenames=args.skip_existing_filenames,
        progress_callback=emit_json_progress if args.json_progress else None,
    )
    pp(output)


if __name__ == "__main__":
    main()
