"""Async per-domain token-bucket rate limiter with dynamic server cooldown support."""

from __future__ import annotations

import asyncio
import time


class AsyncRateLimiter:
    """Controls request rate for a single target domain using a token bucket.

    Also supports cooperative pause windows triggered by HTTP 429 Retry-After
    or low x-ratelimit-remaining response headers.
    """

    def __init__(self, requests_per_second: float = 5.0, burst_size: int = 5) -> None:
        if requests_per_second <= 0:
            raise ValueError("requests_per_second must be positive")
        if burst_size < 1:
            raise ValueError("burst_size must be >= 1")
        self._rate = float(requests_per_second)
        self._capacity = float(burst_size)
        self._tokens = float(burst_size)
        self._last_refill = time.monotonic()
        self._cooldown_until = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until one request token is available and any server cooldown has elapsed."""
        while True:
            async with self._lock:
                now = time.monotonic()
                if now < self._cooldown_until:
                    wait_for = self._cooldown_until - now
                else:
                    elapsed = max(0.0, now - self._last_refill)
                    self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                    self._last_refill = now
                    if self._tokens >= 1.0:
                        self._tokens -= 1.0
                        return
                    wait_for = (1.0 - self._tokens) / self._rate
            await asyncio.sleep(min(wait_for, 5.0))

    async def pause_for(self, seconds: float) -> None:
        """Apply a cooperative domain-wide pause (e.g. after HTTP 429 or low quota)."""
        if seconds <= 0:
            return
        async with self._lock:
            target = time.monotonic() + seconds
            if target > self._cooldown_until:
                self._cooldown_until = target
                self._tokens = 0.0
                self._last_refill = target
