"""Centralized retry helpers with exponential backoff for all external API calls."""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, TypeVar

import requests

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


def is_retryable_api_error(exc: Exception) -> bool:
    """Return True for transient network, timeout, 429 rate-limit, and 5xx server errors."""
    if isinstance(exc, (requests.Timeout, requests.ConnectionError, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code in RETRYABLE_STATUS_CODES

    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(status_code, int) and status_code in RETRYABLE_STATUS_CODES:
        return True

    msg = str(exc).lower()
    transient_markers = (
        "429",
        "resource_exhausted",
        "quota",
        "rate limit",
        "500",
        "502",
        "503",
        "504",
        "timeout",
        "timed out",
        "temporarily unavailable",
        "internal error",
        "deadline exceeded",
        "connection reset",
    )
    return any(marker in msg for marker in transient_markers)


def _compute_backoff(attempt: int, base_delay: float, max_delay: float) -> float:
    exp = min(max_delay, base_delay * (2 ** (attempt - 1)))
    jitter = random.uniform(0.0, min(1.0, exp * 0.25))
    return min(max_delay, exp + jitter)


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    retryable_exceptions: tuple[type[BaseException], ...] = (Exception,),
    should_retry: Callable[[Exception], bool] | None = None,
    label: str = "API",
) -> T:
    """Execute `fn` with exponential backoff and jitter on retryable errors."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except retryable_exceptions as exc:
            if not isinstance(exc, Exception):
                raise
            last_exc = exc
            can_retry = should_retry(exc) if should_retry is not None else is_retryable_api_error(exc)
            if not can_retry or attempt >= max_attempts:
                raise
            delay = _compute_backoff(attempt, base_delay, max_delay)
            logger.warning(
                "[%s] Erreur transitoire (tentative %d/%d) : %s — nouvel essai dans %.1fs",
                label,
                attempt,
                max_attempts,
                exc,
                delay,
            )
            time.sleep(delay)

    assert last_exc is not None
    raise last_exc


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
        if seconds >= 0:
            return seconds
    except ValueError:
        return None
    return None


def request_with_retry(
    method: str,
    url: str,
    *,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 30.0,
    timeout: float = 30.0,
    retry_statuses: frozenset[int] = RETRYABLE_STATUS_CODES,
    label: str | None = None,
    **kwargs,
) -> requests.Response:
    """Perform an HTTP request with exponential backoff on timeouts and 429/5xx responses."""
    op_label = label or f"{method.upper()} {url.split('?')[0]}"
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.request(method, url, timeout=timeout, **kwargs)
            if resp.status_code in retry_statuses and attempt < max_attempts:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                delay = min(max_delay, retry_after) if retry_after is not None else _compute_backoff(
                    attempt, base_delay, max_delay
                )
                logger.warning(
                    "[%s] HTTP %d (tentative %d/%d) — nouvel essai dans %.1fs",
                    op_label,
                    resp.status_code,
                    attempt,
                    max_attempts,
                    delay,
                )
                time.sleep(delay)
                continue
            return resp
        except requests.RequestException as exc:
            last_exc = exc
            if attempt >= max_attempts:
                raise
            delay = _compute_backoff(attempt, base_delay, max_delay)
            logger.warning(
                "[%s] Erreur réseau (tentative %d/%d) : %s — nouvel essai dans %.1fs",
                op_label,
                attempt,
                max_attempts,
                exc,
                delay,
            )
            time.sleep(delay)

    assert last_exc is not None
    raise last_exc
