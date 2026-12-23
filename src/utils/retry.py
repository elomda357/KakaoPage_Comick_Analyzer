"""Error classification and async retry helpers for HTTP & network operations."""

from __future__ import annotations

import asyncio
import random
from typing import Awaitable, Callable, Optional, TypeVar

import httpx

from src.core.logger import get_logger

logger = get_logger("utils.retry")

T = TypeVar("T")

RECOVERABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524})
PERMANENT_STATUS_CODES = frozenset({400, 401, 403, 404, 405, 410, 422})


class PlatformError(Exception):
    """Base error for KakaoPage / Comick API failures."""


class RecoverableRequestError(PlatformError):
    """Transient HTTP or transport failure that may succeed on retry."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class PermanentRequestError(PlatformError):
    """Non-recoverable HTTP or schema error that should not be retried indefinitely."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ApiSchemaChangedError(PermanentRequestError):
    """Raised when a platform's JSON/API schema changes unexpectedly."""


def parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    """Parse numeric Retry-After header seconds if present."""
    if not header_value:
        return None
    try:
        val = float(header_value.strip())
        return max(0.0, val)
    except ValueError:
        return None


def classify_http_status(status_code: int, url: str, retry_after_header: Optional[str] = None) -> Optional[PlatformError]:
    """Return None for 2xx, RecoverableRequestError for transient errors, PermanentRequestError otherwise."""
    if 200 <= status_code < 300:
        return None
    retry_after = parse_retry_after(retry_after_header)
    if status_code in RECOVERABLE_STATUS_CODES or status_code >= 500:
        return RecoverableRequestError(
            f"Recoverable HTTP {status_code} for {url}",
            status_code=status_code,
            retry_after=retry_after,
        )
    if status_code in PERMANENT_STATUS_CODES or 400 <= status_code < 500:
        return PermanentRequestError(
            f"Permanent HTTP {status_code} for {url}",
            status_code=status_code,
        )
    return RecoverableRequestError(f"Unexpected HTTP {status_code} for {url}", status_code=status_code)


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int = 4,
    backoff_base: float = 1.2,
    backoff_max: float = 30.0,
    context: str = "request",
    on_retry: Optional[Callable[[int, Exception, float], Awaitable[None]]] = None,
) -> T:
    """Execute an async callable with exponential backoff + jitter on recoverable errors only."""
    attempt = 0
    while True:
        try:
            return await operation()
        except PermanentRequestError:
            raise
        except (
            RecoverableRequestError,
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.RemoteProtocolError,
            httpx.ConnectError,
            asyncio.TimeoutError,
        ) as exc:
            attempt += 1
            if attempt > max_retries:
                logger.error(
                    f"{context} exhausted retries ({max_retries}): {exc}",
                    extra={"structured": {"context": context, "attempts": attempt, "error": str(exc)}},
                )
                raise

            retry_after = getattr(exc, "retry_after", None)
            if retry_after is not None and retry_after > 0:
                delay = min(backoff_max, retry_after + random.uniform(0.1, 0.6))
            else:
                delay = min(backoff_max, (backoff_base * (2 ** (attempt - 1))) + random.uniform(0.05, 0.5))

            logger.warning(
                f"{context} failed (attempt {attempt}/{max_retries}): {exc}; retrying in {delay:.2f}s",
                extra={"structured": {"context": context, "attempt": attempt, "delay": round(delay, 2)}},
            )
            if on_retry is not None:
                await on_retry(attempt, exc, delay)
            await asyncio.sleep(delay)
