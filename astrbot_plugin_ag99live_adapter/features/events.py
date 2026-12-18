from __future__ import annotations

import asyncio
import inspect
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from math import isfinite
from time import time
from typing import Any
from uuid import uuid4

from .values import snapshot_json_value


_logger = logging.getLogger(__name__)
_MAX_RETAINED_EVENT_IDS = 2048
_MAX_EVENT_TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class FeatureEvent:
    scope_id: str
    source_id: str
    kind: str
    payload: Mapping[str, Any]
    occurred_at_epoch_ms: int
    expires_at_epoch_ms: int
    event_id: str = field(default_factory=lambda: uuid4().hex)
    coalesce_key: str | None = None
    correlation_id: str | None = None
    cancel_event: asyncio.Event = field(
        default_factory=asyncio.Event,
        compare=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        for field_name in ("scope_id", "source_id", "kind", "event_id"):
            if not str(getattr(self, field_name) or "").strip():
                raise ValueError(f"feature_event_{field_name}_required")
        if not isinstance(self.payload, Mapping):
            raise TypeError("feature_event_payload_must_be_object")
        if self.expires_at_epoch_ms <= self.occurred_at_epoch_ms:
            raise ValueError("feature_event_expiry_invalid")
        object.__setattr__(
            self,
            "payload",
            snapshot_json_value(self.payload, immutable=True),
        )

    @classmethod
    def create(
        cls,
        *,
        scope_id: str,
        source_id: str,
        kind: str,
        payload: Mapping[str, Any],
        ttl_seconds: float = 30.0,
        event_id: str | None = None,
        coalesce_key: str | None = None,
        correlation_id: str | None = None,
    ) -> FeatureEvent:
        ttl_value = float(ttl_seconds)
        if not isfinite(ttl_value) or not 0 < ttl_value <= _MAX_EVENT_TTL_SECONDS:
            raise ValueError("feature_event_ttl_invalid")
        now_ms = int(time() * 1000)
        ttl_ms = int(ttl_value * 1000)
        return cls(
            scope_id=scope_id,
            source_id=source_id,
            kind=kind,
            payload=payload,
            occurred_at_epoch_ms=now_ms,
            expires_at_epoch_ms=now_ms + ttl_ms,
            event_id=event_id or uuid4().hex,
            coalesce_key=coalesce_key,
            correlation_id=correlation_id,
        )

    @property
    def expired(self) -> bool:
        return int(time() * 1000) >= self.expires_at_epoch_ms


FeatureEventHandler = Callable[
    [FeatureEvent],
    Awaitable[None] | None,
]


class FeatureEventBus:
    """Push low-rate, expiring facts to registered feature handlers."""

    def __init__(self) -> None:
        self._listeners: dict[
            int,
            tuple[str, str | None, FeatureEventHandler],
        ] = {}
        self._retained: OrderedDict[tuple[str, str], FeatureEvent] = OrderedDict()
        self._coalesced: dict[
            tuple[str, str, str, str],
            tuple[str, str],
        ] = {}
        self._seen_ids: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._next_listener_id = 0

    def subscribe(
        self,
        kind: str,
        handler: FeatureEventHandler,
        *,
        scope_id: str | None = None,
    ) -> Callable[[], None]:
        if not kind.strip():
            raise ValueError("feature_event_kind_required")
        self._next_listener_id += 1
        listener_id = self._next_listener_id
        self._listeners[listener_id] = (kind, scope_id, handler)

        def unsubscribe() -> None:
            self._listeners.pop(listener_id, None)

        return unsubscribe

    async def publish(self, event: FeatureEvent) -> int:
        self._prune_retained()
        event_identity = (event.scope_id, event.event_id)
        if event.expired or event_identity in self._seen_ids:
            return 0
        self._seen_ids[event_identity] = event.expires_at_epoch_ms
        while len(self._seen_ids) > _MAX_RETAINED_EVENT_IDS:
            self._seen_ids.popitem(last=False)
        coalesce_identity = self._coalesce_identity(event)
        if coalesce_identity is not None:
            previous_identity = self._coalesced.get(coalesce_identity)
            previous = (
                self._retained.pop(previous_identity, None)
                if previous_identity
                else None
            )
            if previous is not None:
                previous.cancel_event.set()
            self._coalesced[coalesce_identity] = event_identity
        self._retained[event_identity] = event
        while len(self._retained) > _MAX_RETAINED_EVENT_IDS:
            oldest_identity, oldest = self._retained.popitem(last=False)
            oldest.cancel_event.set()
            self._drop_coalesced(oldest_identity, oldest)

        delivered = 0
        for kind, scope_id, handler in tuple(self._listeners.values()):
            if kind != event.kind or (
                scope_id is not None and scope_id != event.scope_id
            ):
                continue
            if event.expired or event.cancel_event.is_set():
                break
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result
                delivered += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                _logger.exception(
                    "Feature event handler failed: source=%s kind=%s scope=%s",
                    event.source_id,
                    event.kind,
                    event.scope_id,
                )
        return delivered

    def cancel(self, scope_id: str, event_id: str) -> bool:
        identity = (scope_id, event_id)
        event = self._retained.get(identity)
        if event is None or event.expired:
            return False
        event.cancel_event.set()
        self._drop_coalesced(identity, event)
        return True

    def clear_scope(self, scope_id: str) -> None:
        for identity, event in tuple(self._retained.items()):
            if event.scope_id != scope_id:
                continue
            self._retained.pop(identity, None)
            event.cancel_event.set()
            self._drop_coalesced(identity, event)
        for event_scope, event_id in tuple(self._seen_ids):
            if event_scope == scope_id:
                self._seen_ids.pop((event_scope, event_id), None)

    def _prune_retained(self) -> None:
        for identity, event in tuple(self._retained.items()):
            if event.expired:
                self._retained.pop(identity, None)
                event.cancel_event.set()
                self._drop_coalesced(identity, event)
        now_ms = int(time() * 1000)
        for event_identity, expires_at_epoch_ms in tuple(self._seen_ids.items()):
            if expires_at_epoch_ms <= now_ms:
                self._seen_ids.pop(event_identity, None)

    @staticmethod
    def _coalesce_identity(
        event: FeatureEvent,
    ) -> tuple[str, str, str, str] | None:
        if event.coalesce_key is None:
            return None
        return (
            event.scope_id,
            event.source_id,
            event.kind,
            event.coalesce_key,
        )

    def _drop_coalesced(
        self,
        event_id: tuple[str, str],
        event: FeatureEvent,
    ) -> None:
        identity = self._coalesce_identity(event)
        if identity is not None and self._coalesced.get(identity) == event_id:
            self._coalesced.pop(identity, None)


__all__ = ["FeatureEvent", "FeatureEventBus"]
