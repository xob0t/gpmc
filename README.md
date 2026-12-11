# GPMC

Google Photos Mobile Client based on the reverse-engineered mobile API. “Mobile” refers to the API it uses, not the platforms it runs on—GPMC is a cross-platform Python library and CLI.

---

## CLI Demo

![cli demo](media/gpmc-demo.webp)

## Features

- Unlimited uploads in original quality (can be disabled).
- Use as a CLI tool or Python library.
- Skips files already present in your account (based on hash check).
- Optional filename-based duplicate check (`--skip-existing-filenames`) to prevent re-uploading files with modified EXIF metadata if the filename already exists in the destination.
- Upload individual files or entire directories, with optional recursive scanning.
- Album creation based on directory structure or custom album name.
- Real-time progress tracking, with a summary (files, size, average speed) after each run.
- Configurable threads for faster uploads (default: 1).
- Hash cache: files that did not change since they were last hashed are not hashed again (`--no-hash-cache` to turn off).
- Dry run (`--dry-run`): see which files are already in Google Photos and which would be uploaded, without uploading anything.
- Resume (`--resume`): an interrupted run, or one with failed files, continues where it stopped with its original options, album step included.
- Network loss: uploads wait for the connection to come back and retry the file instead of failing it (`--network-wait`).
- Speed limit (`--limit-rate 2M`) shared by all upload threads.
- All-time upload totals per account (`--stats`).

### If you'd prefer a GUI client, use [https://github.com/xob0t/gotohp](https://github.com/xob0t/gotohp)

## Installation

Run the command:

```bash
pip install --upgrade gpmc
```

## Example Usage

> [!NOTE]
> If auth_data is omitted, `GP_AUTH_DATA` env variable will be used

### Python Client

```python
from gpmc import Client

path = "/path/to/media_file.jpg" # file or dir path
auth_data = "androidId=216e583113f43c75&app=com.google.android.app..."


client = Client(auth_data=auth_data)
output = client.upload(target=path, show_progress=True)

print(output)

# {"/absolute/path/to/media_file.jpg": "google_photos_media_key"}

```

```python
report = client.dry_run(target=path, recursive=True)   # nothing is uploaded
print(report["upload_count"], report["upload_bytes"])

client.upload(target=path, limit_rate="2M", network_wait=600)
print(client.last_run_stats.as_dict())                  # counts, bytes, average speed of the run

if client.pending_upload():                              # the last run was interrupted or had failures
    client.resume_upload(show_progress=True)

print(client.upload_stats())                             # all-time totals
```

### CLI

```bash
gpmc "/path/to/media_file.jpg" --progress --auth_data "androidId=216e583113f43c75&app=com.google.android.app..."
```

For programmatic consumers, `--json-progress` writes one versioned JSON object per line (NDJSON) to stderr while keeping the final result on stdout:

```bash
gpmc "/path/to/media_file.jpg" --json-progress 2>progress.ndjson
```

Each event has a stable discriminator and version, for example:

```json
{"version":1,"type":"progress","operation":"upload","phase":"uploading","path":"/path/to/media_file.jpg","filename":"media_file.jpg","bytes_completed":1048576,"bytes_total":8388608}
```

More examples:

```bash
gpmc /path/to/photos --recursive --dry-run          # what is already uploaded, what would be uploaded
gpmc /path/to/photos --recursive --dry-run --json   # the same report as JSON
gpmc /path/to/photos --recursive --limit-rate 2M    # cap the total upload speed at 2 MiB/s
gpmc --resume --progress                            # continue the last interrupted or partly failed run
gpmc --stats                                        # all-time totals for the account
```

The hash cache is shared by all accounts and kept in `~/.gpmc/sha1.cache.json`. The upload journal (`upload-journal.json`) and the totals (`stats.json`) are kept per account in `~/.gpmc/<email>/`. The journal holds one run: starting a new upload replaces it, and it is removed once a run finishes with no failed files.

```text
usage: gpmc [-h] [--auth_data AUTH_DATA] [--album ALBUM | --album-id ALBUM_ID] [--proxy PROXY] [--progress] [--json-progress] [--recursive] [--threads THREADS] [--force-upload] [--delete-from-host] [--use-quota] [--saver]
            [--timeout TIMEOUT] [--skip-existing-filenames] [--dry-run] [--resume] [--stats] [--json] [--limit-rate LIMIT_RATE] [--network-wait NETWORK_WAIT] [--no-hash-cache]
            [--log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}] [--filter FILTER] [--exclude] [--regex] [--ignore-case] [--match-path]
            [path]

Google Photos mobile client.

positional arguments:
  path                  Path to the file or directory to upload. Not needed with --resume or --stats.

options:
  -h, --help            show this help message and exit
  --auth_data AUTH_DATA
                        Google auth data for authentication. If not provided, `GP_AUTH_DATA` env variable will be used.
  --album ALBUM         Add uploaded media to an album with given name. If set to 'AUTO', albums will be created based on the immediate parent directory of each file.
                        Example for using 'AUTO':
                        When uploading '/foo':
                        '/foo/image1.jpg' goes to 'foo'
                        '/foo/bar/image2.jpg' goes to 'bar'
                        '/foo/bar/foo/image3.jpg' goes to 'foo' (distinct from the first 'foo' album)
  --album-id ALBUM_ID   Add uploaded media to an existing album by its id (album media key). Cannot be combined with --album.
  --proxy PROXY         Proxy to use. Format: `protocol://username:password@host:port`
  --progress            Display upload progress.
  --recursive           Scan the directory recursively.
  --threads THREADS     Number of threads to run uploads with. Defaults to 1.
  --force-upload        Upload files regardless of their presence in Google Photos (determined by hash).
  --delete-from-host    Delete uploaded files from source path.
  --use-quota           Uploaded files will count against your Google Photos storage quota.
  --saver               Upload files in storage saver quality.
  --timeout TIMEOUT     Requests timeout, seconds. Defaults to 60.
  --skip-existing-filenames
                        Synchronize local media cache and skip uploading files
                        with duplicate filenames.
  --dry-run             Report which files are already in Google Photos and which would be uploaded. Uploads nothing.
  --resume              Continue the last upload that was interrupted or had failed files, with its original options.
  --stats               Show all-time upload totals for the account and exit.
  --json                With --dry-run or --stats, print the result as JSON.
  --limit-rate LIMIT_RATE
                        Cap the total upload speed, e.g. 500K, 2M or 1G (bytes per second, binary units).
  --network-wait NETWORK_WAIT
                        When the connection drops, wait up to this many seconds for it to return, then retry the file.
                        0 fails it at once. Defaults to 1800; --resume reuses the original run's.
  --no-hash-cache       Hash every file again instead of reusing hashes of files that did not change.
  --log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}
                        Set the logging level (default: INFO)


File Filter Options:
  --filter FILTER       Filter expression.
  --exclude             Exclude files matching the filter.
  --regex               Use regex for filtering.
  --ignore-case         Perform case-insensitive matching.
  --match-path          Check for matches in the path, not just the filename.
```

## auth_data? Where Do I Get Mine?

You only need to do this once.

### Option 1 - ReVanced. No root required

1. Install Google Photos ReVanced on your device.
    - Install GmsCore [https://github.com/ReVanced/GmsCore/releases](https://github.com/ReVanced/GmsCore/releases)
    - Install patched apk [https://github.com/j-hc/revanced-magisk-module/releases](https://github.com/j-hc/revanced-magisk-module/releases) or patch it yourself
2. Connect the device to your PC via ADB.
3. Open the terminal on your PC and execute

    Windows

    ```cmd
    adb logcat | FINDSTR "auth%2Fphotos.native"
    ```

    Linux/Mac

    ```shell
    adb logcat | grep "auth%2Fphotos.native"
    ```

4. If you are already using ReVanced - remove Google Account from GmsCore.
5. Open Google Photos ReVanced on your device and log into your account.
6. One or more identical GmsCore logs should appear in the terminal.
7. Copy text from `androidId=` to the end of the line from any log.
8. That's it! 🎉

### Option 2 - Official apk. Root required

<details>
  <summary><strong>Click to expand</strong></summary>

1. Get a rooted android device or an emulator. Recommended Android versions 9-13
2. Connect the device to your PC via ADB.
3. Install [HTTP Toolkit](https://httptoolkit.com)
4. In HTTP Toolkit, select Intercept - `Android Device via ADB`. Filter traffic with

    ```text
    contains(https://www.googleapis.com/auth/photos.native)
    ```

    Or if you have an older version of Google Photos, try

    ```text
    contains(www.googleapis.com%2Fauth%2Fplus.photos.readwrite)
    ```

5. Open Google Photos app and login with your account.
6. A single request should appear.  
   Copy request body as text.  
   ![http_toolkit_tip](media/image.png)
7. Now you've got yourself your auth_data! 🎉

#### Troubleshooting

- __No Auth Request Intercepted__  
  1. Log out of your Google account.
  2. Log in again.
  3. Try `Android App via Frida` interception method in HTTP Toolkit.

</details>

## Tools based on gpmc

- Dockerized folder monitoring [Google Photos Uploader](https://github.com/giuseppe99barchetta/Google-Photos-Uploader) by @giuseppe99barchetta

## My Other Google Photos Scripts And Tools

- Web api python client: [https://github.com/xob0t/google_photos_web_client](https://github.com/xob0t/google_photos_web_client)
- Disguise any file as media for GP to accept and store it: [https://github.com/xob0t/gp-file-hide](https://github.com/xob0t/gp-file-hide)
- Manage library with bulk operations: [https://github.com/xob0t/Google-Photos-Toolkit](https://github.com/xob0t/Google-Photos-Toolkit)
