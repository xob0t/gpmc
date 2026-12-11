"""Shared upload speed limit."""

import re
import time
from threading import Lock

_UNITS = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3}


def parse_rate(value: str | int | None) -> int | None:
    """
    Parse a speed limit such as `500K`, `2M` or `1.5MB` into bytes per second.

    Units are binary (K = 1024 bytes). A plain number is bytes per second.
    `None`, `0` or an empty string mean no limit.

    Raises:
        ValueError: If the value cannot be parsed.
    """
    if value is None:
        return None
    if isinstance(value, int):
        if value < 0:
            raise ValueError("Rate limit cannot be negative.")
        return value or None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMG]?)(?:I?B)?(?:/S)?\s*", value.upper())
    if not match:
        raise ValueError(f"Invalid rate limit '{value}'. Use a number of bytes per second, or a size like 500K, 2M or 1G.")
    rate = int(float(match.group(1)) * _UNITS[match.group(2)])
    return rate or None


class RateLimiter:
    """
    Token bucket shared by every upload thread, so the total upload speed stays under the limit.

    The bucket holds up to one second of traffic, which keeps bursts short.
    """

    def __init__(self, bytes_per_second: int) -> None:
        if bytes_per_second <= 0:
            raise ValueError("bytes_per_second must be positive.")
        self.rate = bytes_per_second
        self._tokens = float(bytes_per_second)
        self._updated = time.monotonic()
        self._lock = Lock()

    def acquire(self, amount: int) -> None:
        """Block until `amount` bytes may be sent."""
        while amount > 0:
            chunk = min(amount, self.rate)
            with self._lock:
                now = time.monotonic()
                self._tokens = min(float(self.rate), self._tokens + (now - self._updated) * self.rate)
                self._updated = now
                if self._tokens >= chunk:
                    self._tokens -= chunk
                    amount -= chunk
                    continue
                wait = (chunk - self._tokens) / self.rate
            time.sleep(wait)
