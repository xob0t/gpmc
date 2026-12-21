"""Acquire an Embedded Setup cookie from an installed Google Chrome browser.

The browser is launched directly rather than through Playwright or a driver.
Only Chrome's local DevTools endpoint is used, and the user performs sign-in
manually in the headed browser.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

EMBEDDED_SETUP_URL = "https://accounts.google.com/EmbeddedSetup"
OAUTH_COOKIE_URL = "https://accounts.google.com/"


class NativeChromeError(Exception):
    """Raised when native Chrome cannot complete interactive cookie capture."""


def find_chrome_executable(explicit_path: str | None = None) -> str:
    """Locate a full Google Chrome installation without using a browser driver."""
    if explicit_path:
        path = Path(explicit_path).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
        raise NativeChromeError(f"Google Chrome executable not found: {explicit_path}")

    system = platform.system()
    candidates = []
    if system == "Darwin":
        candidates.append(
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        candidates.append(
            str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        )
    elif system == "Windows":
        local = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("PROGRAMFILES", "C:/Program Files")
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")
        candidates.extend(
            [
                f"{program_files}/Google/Chrome/Application/chrome.exe",
                f"{program_files_x86}/Google/Chrome/Application/chrome.exe",
                f"{local}/Google/Chrome/Application/chrome.exe",
            ]
        )
    else:
        for command in ("google-chrome", "google-chrome-stable", "chrome"):
            executable = shutil.which(command)
            if executable:
                candidates.append(executable)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    raise NativeChromeError(
        "Google Chrome was not found; install Chrome or pass --chrome-path"
    )


def find_oauth_cookie(cookies: Iterable[Mapping[str, Any]]) -> str | None:
    """Select the Google Embedded Setup OAuth cookie from CDP cookie data."""
    for cookie in cookies:
        domain = str(cookie.get("domain", "")).lstrip(".").lower()
        value = cookie.get("value")
        if (
            cookie.get("name") == "oauth_token"
            and value
            and domain in {"accounts.google.com", "google.com"}
        ):
            return str(value)
    return None


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_exact(sock: socket.socket, size: int) -> bytes:
    chunks = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise NativeChromeError("Chrome closed its DevTools connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class _WebSocket:
    """Minimal WebSocket client for Chrome's localhost DevTools protocol."""

    def __init__(self, url: str):
        parsed = urlsplit(url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise NativeChromeError("Chrome returned an invalid DevTools endpoint")
        host = parsed.hostname
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise NativeChromeError("refusing a non-local Chrome DevTools endpoint")

        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        raw = socket.create_connection((host, port), timeout=5)
        if parsed.scheme == "wss":
            context = ssl.create_default_context()
            raw = context.wrap_socket(raw, server_hostname=host)
        self.sock = raw
        self.sock.settimeout(5)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        request = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Origin: http://127.0.0.1\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise NativeChromeError("Chrome rejected the DevTools connection")
            response.extend(chunk)
            if len(response) > 64 * 1024:
                raise NativeChromeError("Chrome returned an invalid WebSocket response")

        header_bytes = bytes(response).split(b"\r\n\r\n", 1)[0]
        lines = header_bytes.split(b"\r\n")
        if not lines[0].startswith(b"HTTP/1.1 101"):
            raise NativeChromeError("Chrome rejected the DevTools WebSocket upgrade")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        )
        headers = {}
        for line in lines[1:]:
            name, separator, value = line.partition(b":")
            if separator:
                headers[name.strip().lower()] = value.strip()
        if headers.get(b"sec-websocket-accept") != expected:
            raise NativeChromeError("Chrome returned an invalid WebSocket handshake")

    def close(self) -> None:
        self.sock.close()

    def send_json(self, value: Mapping[str, Any]) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
        mask = os.urandom(4)
        if len(payload) < 126:
            header = bytes((0x81, 0x80 | len(payload)))
        elif len(payload) <= 0xFFFF:
            header = bytes((0x81, 0x80 | 126)) + struct.pack("!H", len(payload))
        else:
            header = bytes((0x81, 0x80 | 127)) + struct.pack("!Q", len(payload))
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def receive_json(self) -> Mapping[str, Any]:
        while True:
            first, second = _read_exact(self.sock, 2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", _read_exact(self.sock, 2))[0]
            elif length == 127:
                length = struct.unpack("!Q", _read_exact(self.sock, 8))[0]
            mask = _read_exact(self.sock, 4) if second & 0x80 else None
            payload = _read_exact(self.sock, length)
            if mask:
                payload = bytes(
                    byte ^ mask[index % 4] for index, byte in enumerate(payload)
                )
            if opcode == 0x8:
                raise NativeChromeError("Chrome closed its DevTools connection")
            if opcode == 0x9:
                self.send_json({"type": "pong"})
                continue
            if opcode == 0x1:
                decoded = json.loads(payload.decode("utf-8"))
                if isinstance(decoded, dict):
                    return decoded


def _devtools_target(port: int, process: subprocess.Popen[Any]) -> str:
    version_url = f"http://127.0.0.1:{port}/json/list"
    deadline = time.monotonic() + 15
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise NativeChromeError("Google Chrome exited before login could begin")
        try:
            request = Request(version_url, headers={"User-Agent": "python-port"})
            with urlopen(request, timeout=1) as response:
                targets = json.loads(response.read(256 * 1024).decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return str(target["webSocketDebuggerUrl"])
        except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
        time.sleep(0.2)
    raise NativeChromeError("could not connect to Google Chrome DevTools") from last_error


def obtain_oauth_token_native_chrome(
    *,
    chrome_path: str | None = None,
    proxy: str | None = None,
    timeout: float = 300.0,
    status: Any | None = None,
) -> str:
    """Open installed Chrome and wait for a user login to create oauth_token."""
    if timeout <= 0:
        raise NativeChromeError("Chrome login timeout must be greater than zero")
    executable = find_chrome_executable(chrome_path)
    port = _free_local_port()

    def emit(message: str) -> None:
        if status is not None:
            print(message, file=status)

    with tempfile.TemporaryDirectory(prefix="gpmc-chrome-") as profile:
        command = [
            executable,
            f"--user-data-dir={profile}",
            f"--remote-debugging-port={port}",
            "--remote-allow-origins=http://127.0.0.1",
            "--no-first-run",
            "--no-default-browser-check",
            EMBEDDED_SETUP_URL,
        ]
        if proxy and proxy.strip():
            command.insert(1, f"--proxy-server={proxy.strip()}")

        emit("Opening installed Google Chrome for Google sign-in...")
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise NativeChromeError("could not launch Google Chrome") from exc

        websocket: _WebSocket | None = None
        try:
            websocket = _WebSocket(_devtools_target(port, process))
            emit(
                "Sign in to Google and accept Embedded Setup. Waiting for the "
                "oauth_token cookie..."
            )
            request_id = 0
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                request_id += 1
                websocket.send_json(
                    {
                        "id": request_id,
                        "method": "Storage.getCookies",
                        "params": {},
                    }
                )
                response = websocket.receive_json()
                while response.get("id") != request_id:
                    response = websocket.receive_json()
                if "error" in response:
                    raise NativeChromeError(
                        "could not read cookies from Google Chrome"
                    )
                result = response.get("result", {})
                token = find_oauth_cookie(result.get("cookies", []))
                if token:
                    emit("OAuth cookie received; closing Chrome.")
                    return token
                time.sleep(0.5)
            raise NativeChromeError(
                f"timed out after {timeout:g} seconds waiting for oauth_token"
            )
        except KeyboardInterrupt as exc:
            raise NativeChromeError("interactive Chrome login was cancelled") from exc
        except (OSError, ValueError) as exc:
            raise NativeChromeError(
                "lost the local connection to Google Chrome"
            ) from exc
        finally:
            if websocket is not None:
                websocket.close()
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
