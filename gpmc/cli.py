import argparse
import json
import sys
import threading
from pprint import pp

from .api import DEFAULT_TIMEOUT
from .client import DEFAULT_NETWORK_WAIT, Client
from .rate_limit import parse_rate
from .stats import UploadStatsStore, format_bytes


def main():
    parser = argparse.ArgumentParser(description="Google Photos mobile client.", formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("path", type=str, nargs="?", help="Path to the file or directory to upload. Not needed with --resume or --stats.")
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
    parser.add_argument("--progress", action="store_true", help="Display upload progress.")
    parser.add_argument("--json-progress", action="store_true", help="Emit versioned NDJSON progress events to stderr.")
    parser.add_argument("--recursive", action="store_true", help="Scan the directory recursively.")
    parser.add_argument("--threads", type=int, default=1, help="Number of threads to run uploads with. Defaults to 1.")
    parser.add_argument("--force-upload", action="store_true", help="Upload files regardless of their presence in Google Photos (determined by hash).")
    parser.add_argument("--delete-from-host", action="store_true", help="Delete each file immediately after its individual upload completes.")
    parser.add_argument("--use-quota", action="store_true", help="Uploaded files will count against your Google Photos storage quota.")
    parser.add_argument("--saver", action="store_true", help="Upload files in storage saver quality.")
    parser.add_argument("--timeout", type=int, default=30, help=f"Requests timeout, seconds. Defaults to {DEFAULT_TIMEOUT}.")
    parser.add_argument("--skip-existing-filenames", action="store_true", help="Synchronize cache and skip uploading files with duplicate filenames.")
    parser.add_argument("--dry-run", action="store_true", help="Report which files are already in Google Photos and which would be uploaded. Uploads nothing.")
    parser.add_argument("--resume", action="store_true", help="Continue the last upload that was interrupted or had failed files, with its original options.")
    parser.add_argument("--stats", action="store_true", help="Show all-time upload totals for the account and exit.")
    parser.add_argument("--json", action="store_true", help="With --dry-run or --stats, print the result as JSON.")
    parser.add_argument("--limit-rate", type=str, help="Cap the total upload speed, e.g. 500K, 2M or 1G (bytes per second, binary units).")
    parser.add_argument(
        "--network-wait",
        type=int,
        help=f"When the connection drops, wait up to this many seconds to return, then retry the file. 0 fails it at once. Defaults to {DEFAULT_NETWORK_WAIT}; --resume reuses the original run's.",
    )
    parser.add_argument("--no-hash-cache", action="store_true", help="Hash every file again instead of reusing hashes of files that did not change.")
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
    if sum((args.dry_run, args.resume, args.stats)) > 1:
        parser.error("--dry-run, --resume and --stats cannot be combined")
    if args.resume and args.path:
        parser.error("--resume continues the last run with its own files; do not pass a path")
    if not args.path and not (args.resume or args.stats):
        parser.error("the path argument is required")
    if args.json and not (args.dry_run or args.stats):
        parser.error("--json only applies to --dry-run and --stats")
    try:
        parse_rate(args.limit_rate)
    except ValueError as error:
        parser.error(str(error))

    client = Client(
        auth_data=args.auth_data,
        timeout=args.timeout,
        log_level=args.log_level,
        proxy=args.proxy,
        hash_cache=not args.no_hash_cache,
    )

    if args.stats:
        totals = client.upload_stats()
        print(json.dumps(totals, indent=2) if args.json else UploadStatsStore.describe(totals))
        return

    if args.dry_run:
        report = client.dry_run(
            target=args.path,
            recursive=args.recursive,
            threads=args.threads,
            show_progress=args.progress,
            force_upload=args.force_upload,
            filter_exp=args.filter,
            filter_exclude=args.exclude,
            filter_regex=args.regex,
            filter_ignore_case=args.ignore_case,
            filter_path=args.match_path,
        )
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            for entry in report["entries"]:
                print(f"{'uploaded' if entry['uploaded'] else 'upload  '}  {format_bytes(entry['size']):>10}  {entry['path']}")
            print(f"\nAlready in Google Photos: {report['uploaded_count']} files ({format_bytes(report['uploaded_bytes'])})")
            print(f"Would upload:             {report['upload_count']} files ({format_bytes(report['upload_bytes'])})")
        return

    if args.resume:
        if client.pending_upload() is None:
            parser.exit(1, "gpmc: there is no unfinished upload to resume\n")
        output = client.resume_upload(
            show_progress=args.progress,
            threads=args.threads,
            progress_callback=emit_json_progress if args.json_progress else None,
            limit_rate=args.limit_rate,
            network_wait=args.network_wait,
        )
        pp(output)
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
        limit_rate=args.limit_rate,
        network_wait=DEFAULT_NETWORK_WAIT if args.network_wait is None else args.network_wait,
    )
    pp(output)


if __name__ == "__main__":
    main()
