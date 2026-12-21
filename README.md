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
> GPMC resolves authentication from explicit `auth_data`, an `--auth-file`, `GP_AUTH_DATA`, a named managed account, or the only stored account. Run `gpmc auth` once to add an account before normal uploads.

### Python Client

```python
from gpmc import Client

path = "/path/to/media_file.jpg" # file or dir path
auth_data = "androidId=216e583113f43c75&app=com.google.android.app..."


# Existing explicit credentials continue to work.
client = Client(auth_data=auth_data)

# After `gpmc auth`, omit credentials to use the only stored account,
# or select one when several accounts are stored.
client = Client()
work_client = Client(account="work@example.com")
output = client.upload(target=path, show_progress=True)

print(output)

# {"/absolute/path/to/media_file.jpg": "google_photos_media_key"}

```

### CLI

```bash
# Add an account once, using installed Chrome or manual cookie instructions.
gpmc auth

# Then upload without passing credentials.
gpmc "/path/to/media_file.jpg" --progress

# Select explicitly when several accounts are stored.
gpmc "/path/to/media_file.jpg" --account work@example.com

# Existing explicit credentials continue to work.
gpmc "/path/to/media_file.jpg" --auth-file ./auth-data.txt
gpmc "/path/to/media_file.jpg" --auth_data "androidId=216e583113f43c75&app=com.google.android.app..."
```

For programmatic consumers, `--json-progress` writes one versioned JSON object per line (NDJSON) to stderr while keeping the final result on stdout:

```bash
gpmc "/path/to/media_file.jpg" --json-progress 2>progress.ndjson
```

Each event has a stable discriminator and version, for example:

```json
{"version":1,"type":"progress","operation":"upload","phase":"uploading","path":"/path/to/media_file.jpg","filename":"media_file.jpg","bytes_completed":1048576,"bytes_total":8388608}
```

```text
usage: gpmc [-h] [--auth_data AUTH_DATA] [--auth-file AUTH_FILE] [--account ACCOUNT] [--album ALBUM | --album-id ALBUM_ID] [--proxy PROXY] [--progress] [--recursive] [--threads THREADS] [--force-upload] [--delete-from-host] [--use-quota] [--saver] [--timeout TIMEOUT]
            [--log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}] [--filter FILTER] [--exclude] [--regex] [--ignore-case] [--match-path]
            path

Google Photos mobile client.

positional arguments:
  path                  Path to the file or directory to upload.

options:
  -h, --help            show this help message and exit
  --auth_data AUTH_DATA
                        Google auth data for authentication. Takes precedence over stored accounts.
  --auth-file AUTH_FILE
                        Read Google auth data from a file.
  --account ACCOUNT     Use a managed account by email.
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
  --log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}
                        Set the logging level (default: INFO)


File Filter Options:
  --filter FILTER       Filter expression.
  --exclude             Exclude files matching the filter.
  --regex               Use regex for filtering.
  --ignore-case         Perform case-insensitive matching.
  --match-path          Check for matches in the path, not just the filename.
```

## Authentication and accounts

You only need to authenticate an account once. GPMC stores managed credentials in
`~/.gpmc/accounts` with private permissions where supported; it never prints the
credential.

### Recommended - installed Chrome

```bash
gpmc auth chrome
```

GPMC opens the installed Google Chrome executable with a temporary profile. Sign
in and accept Embedded Setup manually. GPMC reads the `oauth_token` cookie from
Chrome's localhost-only DevTools endpoint, exchanges it, and stores the resulting
GPMC credential. Chrome and the temporary profile are closed when finished.

Use an explicit browser path or timeout if needed:

```bash
gpmc auth chrome --chrome-path /path/to/chrome --chrome-timeout 300
```

### Recommended fallback - manual cookie

```bash
gpmc auth manual
```

Open `https://accounts.google.com/EmbeddedSetup` in a regular browser, sign in,
accept setup, and copy only the Value of the `oauth_token` cookie from developer
tools. Convert it from any of these input forms:

```bash
gpmc auth token '<oauth_token value>'
gpmc auth token --file oauth-token.txt
gpmc auth token < oauth-token.txt
gpmc auth token - < oauth-token.txt
```

If you already have complete GPMC `auth_data`, store it with:

```bash
gpmc auth data '<androidId=...&...&Token=...>'
gpmc auth data '<androidId=...&...&Token=...>' --proxy http://host:port
gpmc auth data --file auth-data.txt
gpmc auth data < auth-data.txt
gpmc auth data - < auth-data.txt
```

Input supplied directly and with `--file` cannot be combined. Before any
credential is stored, GPMC uses it to request a short-lived Google bearer token.
Malformed, rejected, expired, or unverifiable credentials are not persisted, and
an invalid replacement leaves the existing account credential unchanged. Managed
credentials cannot be written to a caller-selected output path.

### Multiple accounts

```bash
gpmc auth list
gpmc auth remove work@example.com
```

There is no default or selected account. With one stored account, uploads use it
automatically. With multiple accounts, an interactive terminal asks which account
to use. Scripts and other non-interactive processes must select one explicitly:

```bash
gpmc /path/to/media --account personal@example.com
```

Python users can do the same with `Client(account="personal@example.com")`.
`Client()` never prompts and requires `account=` when several accounts exist.

### Credential precedence

1. Explicit `--auth_data` or `Client(auth_data=...)`
2. Explicit `--auth-file` or `Client(auth_file=...)`
3. `GP_AUTH_DATA`
4. `--account` or `Client(account=...)`
5. The only stored account
6. Interactive CLI account prompt
7. Otherwise, fail with account-selection guidance

Existing `GP_AUTH_DATA` and `--auth_data` workflows remain supported.

### Advanced - ReVanced. No root required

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

### Advanced - Official apk. Root required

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
