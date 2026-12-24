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
- Sync remote media filenames into the local sqlite cache (`--sync-cache`) and search them (`--search`).
- Upload individual files or entire directories, with optional recursive scanning.
- Album creation based on directory structure or custom album name.
- Real-time progress tracking.
- Configurable threads for faster uploads (default: 1).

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

### CLI

```bash
gpmc "/path/to/media_file.jpg" --progress --auth_data "androidId=216e583113f43c75&app=com.google.android.app..."
```

Sync the local cache and search remote filenames:

```bash
gpmc --sync-cache --auth_data "androidId=216e583113f43c75&app=com.google.android.app..."
gpmc --search "IMG_" --auth_data "androidId=216e583113f43c75&app=com.google.android.app..."
```

Each search result prints as `file_name<TAB>media_key`. Use `--search-limit` to change the maximum number of results (default: 50).

Filenames in search output are escaped reversibly so each result stays on one line and fields remain tab-separated: `\` becomes `\\`, tab becomes `\t`, newline becomes `\n`, and carriage return becomes `\r`. Ordinary filenames are printed unchanged.

For programmatic consumers, `--json-progress` writes one versioned JSON object per line (NDJSON) to stderr while keeping the final result on stdout:

```bash
gpmc "/path/to/media_file.jpg" --json-progress 2>progress.ndjson
```

Each event has a stable discriminator and version, for example:

```json
{"version":1,"type":"progress","operation":"upload","phase":"uploading","path":"/path/to/media_file.jpg","filename":"media_file.jpg","bytes_completed":1048576,"bytes_total":8388608}
```

```text
usage: gpmc [-h] [--auth_data AUTH_DATA] [--album ALBUM | --album-id ALBUM_ID] [--proxy PROXY] [--progress] [--recursive] [--threads THREADS] [--force-upload] [--delete-from-host] [--use-quota] [--saver] [--timeout TIMEOUT]
            [--skip-existing-filenames] [--sync-cache] [--search SEARCH] [--search-limit SEARCH_LIMIT] [--log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}] [--filter FILTER] [--exclude] [--regex] [--ignore-case] [--match-path]
            [path]

Google Photos mobile client.

positional arguments:
  path                  Path to the file or directory to upload. Optional when using --sync-cache or --search.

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
  --sync-cache          Fetch all remote media filenames into the local sqlite cache and exit (or continue with --search).
  --search SEARCH       Search cached remote filenames (case-insensitive substring) and print file_name and media_key.
  --search-limit SEARCH_LIMIT
                        Maximum number of search results. Defaults to 50.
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
