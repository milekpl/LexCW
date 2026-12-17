"""Condition-based wait helpers for Playwright e2e tests.

The e2e suite accumulated ~350 fixed stalling waits (``page.wait_for_timeout``
/ ``time.sleep``) that each burn their full duration even when the awaited
state appears immediately. These helpers replace those with condition polling
that returns as soon as the state is observed, and fail with an actionable
message instead of a downstream assertion error when it never appears.

Usage:
    from tests.e2e.wait_helpers import poll_until, wait_for, wait_for_rows

    wait_for(page, lambda: page.locator('.example-item').count() > 0,
             message='example row after clicking add-example-btn')
    wait_for_rows(page, '#entries-table tbody tr', minimum=3)
    result = poll_until(lambda: search_entry(base_url, hw).get('entries'),
                        timeout_s=10, message='entry visible in search')
"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional

from playwright.sync_api import Page

DEFAULT_TIMEOUT_MS = 10_000
POLL_MS = 100


def wait_for(
    page: Page,
    predicate: Callable[[], bool],
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    poll_ms: int = POLL_MS,
    message: str = "condition",
) -> None:
    """Poll ``predicate`` until it returns truthy.

    Raises AssertionError with ``message`` on timeout so failures point at the
    awaited state instead of at whatever assertion runs next.
    """
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if predicate():
            return
        page.wait_for_timeout(poll_ms)
    raise AssertionError(
        f"Timed out after {timeout_ms}ms waiting for: {message}"
    )


def wait_for_selector(
    page: Page,
    selector: str,
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    state: str = "attached",
    message: Optional[str] = None,
) -> None:
    """``page.wait_for_selector`` with a clearer timeout message."""
    try:
        page.wait_for_selector(selector, timeout=timeout_ms, state=state)
    except Exception as exc:  # playwright.sync_api.TimeoutError
        raise AssertionError(
            message or f"Selector never reached state '{state}': {selector}"
        ) from exc


def wait_for_rows(
    page: Page,
    selector: str,
    *,
    minimum: int = 1,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> None:
    """Wait until ``selector`` matches at least ``minimum`` elements."""
    wait_for(
        page,
        lambda: page.locator(selector).count() >= minimum,
        timeout_ms=timeout_ms,
        message=f">= {minimum} element(s) matching '{selector}'",
    )


def wait_for_count_change(
    page: Page,
    selector: str,
    previous_count: int,
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
) -> None:
    """Wait until the number of ``selector`` elements differs from ``previous_count``."""
    wait_for(
        page,
        lambda: page.locator(selector).count() != previous_count,
        timeout_ms=timeout_ms,
        message=f"'{selector}' count to change from {previous_count}",
    )


def poll_until(
    fn: Callable[[], Any],
    *,
    timeout_s: float = 10.0,
    interval_s: float = 0.5,
    message: str = "condition",
) -> Any:
    """Poll a server-side (or arbitrary) callable until it returns truthy.

    Returns the first truthy value. Raises AssertionError on timeout.
    Replaces ``for _ in range(N): ...; time.sleep(...)`` loops.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        result = fn()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"Timed out after {timeout_s}s polling for: {message}"
            )
        time.sleep(interval_s)