"""Detect lost connectivity and wait for it to come back."""

import time
from collections.abc import Callable

import requests

CONNECTIVITY_PROBE_URL = "https://www.gstatic.com/generate_204"

_NETWORK_ERROR_MARKERS = (
    "connection reset",
    "connection refused",
    "connection aborted",
    "broken pipe",
    "no such host",
    "name or service not known",
    "temporary failure in name resolution",
    "network is unreachable",
    "network is down",
    "max retries exceeded",
    "remote end closed connection",
    "timed out",
)


def is_network_error(error: BaseException) -> bool:
    """Report whether an upload failure looks like a connectivity problem rather than a server-side rejection."""
    if isinstance(error, (requests.ConnectionError, requests.Timeout, ConnectionError, TimeoutError)):
        return True
    if isinstance(error, requests.HTTPError):
        return False
    message = str(error).lower()
    return any(marker in message for marker in _NETWORK_ERROR_MARKERS)


def is_online(proxy: str = "", timeout: float = 5) -> bool:
    """Return True when a cheap request to a Google endpoint succeeds."""
    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        response = requests.get(CONNECTIVITY_PROBE_URL, timeout=timeout, proxies=proxies)
    except requests.RequestException:
        return False
    return response.status_code < 500


def wait_for_network(
    max_wait: float,
    proxy: str = "",
    interval: float = 5,
    on_wait: Callable[[float], None] | None = None,
    probe: Callable[[], bool] | None = None,
) -> bool:
    """
    Block until the network is reachable again.

    Args:
        max_wait: Give up after this many seconds. 0 or less checks once.
        proxy: Proxy to send the probe through.
        interval: Seconds between probes.
        on_wait: Called with the seconds waited so far before each sleep.
        probe: Replacement reachability check, mainly for tests.

    Returns:
        bool: True if the network came back, False if `max_wait` passed first.
    """
    check = probe or (lambda: is_online(proxy))
    started = time.monotonic()
    while True:
        if check():
            return True
        waited = time.monotonic() - started
        if waited >= max_wait:
            return False
        if on_wait:
            on_wait(waited)
        time.sleep(min(interval, max(max_wait - waited, 0)))
