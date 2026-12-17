"""Bounded capture-owned warming of existing Memory read caches.

No Turn, history write or input-dependent Prompt is created. Formal collectors
still resolve current identity/config/history and use Memory's own cache keys.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from astrbot.api import logger


class InputPreparation:
    """Own a bounded, cancellable input-preparation task for one capture."""

    def __init__(
        self,
        *,
        prepare_memory_cache: Callable[[Any], Awaitable[str]],
        build_event: Callable[[], Any],
    ) -> None:
        self._prepare_memory_cache = prepare_memory_cache
        self._build_event = build_event
        self._task: asyncio.Task | None = None
        self._capture_id: str | None = None

    def start(self, capture_id: str) -> None:
        if self._capture_id == capture_id:
            return
        self.cancel()
        # Freeze the authenticated adapter identity before any await/profile change.
        try:
            event = self._build_event()
        except Exception as exc:
            logger.debug("Input preparation skipped: capture_id=%s error=%s", capture_id, exc)
            return
        self._capture_id = capture_id
        self._task = asyncio.create_task(self._run(event, capture_id))

    def cancel(self, capture_id: str | None = None) -> None:
        if capture_id is not None and self._capture_id != capture_id:
            return
        if self._task is not None:
            self._task.cancel()
        self._task = None
        self._capture_id = None

    async def _run(self, event: Any, capture_id: str) -> None:
        started = time.perf_counter()
        status = "started"
        logger.debug("DIAG input.prepare: capture_id=%s stage=%s", capture_id, status)
        try:
            async with asyncio.timeout(5):
                status = await self._prepare_memory_cache(event)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:  # Optional speculation cannot fail ordinary input.
            status = "failed"
            logger.debug("Input preparation failed: capture_id=%s error=%s", capture_id, exc)
        finally:
            logger.debug(
                "DIAG input.prepare: capture_id=%s stage=%s kind=memory_cache elapsed_ms=%.1f epoch_ms=%s",
                capture_id, status, (time.perf_counter() - started) * 1000,
                time.time_ns() // 1_000_000,
            )
