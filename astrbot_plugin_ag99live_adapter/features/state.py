from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from math import isfinite
from time import time
from typing import Any

from .values import snapshot_json_value


_DEFAULT_MAX_ENTRIES = 512
_MAX_STATE_TTL_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class FeatureStateEntry:
    scope_id: str
    key: str
    source_id: str
    value: Any
    revision: int
    observed_at_epoch_ms: int
    expires_at_epoch_ms: int

    @property
    def expired(self) -> bool:
        return int(time() * 1000) >= self.expires_at_epoch_ms


class FeatureStatePool:
    """Bounded latest-value state; event history belongs to the event bus."""

    def __init__(self, *, max_entries: int = _DEFAULT_MAX_ENTRIES) -> None:
        if max_entries < 1:
            raise ValueError("feature_state_max_entries_invalid")
        self._max_entries = max_entries
        self._entries: OrderedDict[
            tuple[str, str],
            FeatureStateEntry,
        ] = OrderedDict()
        self._revision = 0

    def set(
        self,
        *,
        scope_id: str,
        key: str,
        source_id: str,
        value: Any,
        ttl_seconds: float,
    ) -> FeatureStateEntry:
        if not scope_id.strip() or not key.strip() or not source_id.strip():
            raise ValueError("feature_state_identity_required")
        ttl_value = float(ttl_seconds)
        if not isfinite(ttl_value) or not 0 < ttl_value <= _MAX_STATE_TTL_SECONDS:
            raise ValueError("feature_state_ttl_invalid")
        ttl_ms = int(ttl_value * 1000)
        now_ms = int(time() * 1000)
        identity = (scope_id, key)
        self._revision += 1
        entry = FeatureStateEntry(
            scope_id=scope_id,
            key=key,
            source_id=source_id,
            value=snapshot_json_value(value),
            revision=self._revision,
            observed_at_epoch_ms=now_ms,
            expires_at_epoch_ms=now_ms + ttl_ms,
        )
        self._entries[identity] = entry
        self._entries.move_to_end(identity)
        self._prune_expired()
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
        return self._copy(entry)

    def get(self, *, scope_id: str, key: str) -> FeatureStateEntry | None:
        self._prune_expired()
        entry = self._entries.get((scope_id, key))
        if entry is None:
            return None
        self._entries.move_to_end((scope_id, key))
        return self._copy(entry)

    def snapshot(self, *, scope_id: str) -> dict[str, FeatureStateEntry]:
        self._prune_expired()
        return {
            key: self._copy(entry)
            for (entry_scope, key), entry in self._entries.items()
            if entry_scope == scope_id
        }

    def clear_scope(self, scope_id: str) -> None:
        for identity in tuple(self._entries):
            if identity[0] == scope_id:
                self._entries.pop(identity, None)

    def _prune_expired(self) -> None:
        for identity, entry in tuple(self._entries.items()):
            if entry.expired:
                self._entries.pop(identity, None)

    @staticmethod
    def _copy(entry: FeatureStateEntry) -> FeatureStateEntry:
        return FeatureStateEntry(
            scope_id=entry.scope_id,
            key=entry.key,
            source_id=entry.source_id,
            value=snapshot_json_value(entry.value),
            revision=entry.revision,
            observed_at_epoch_ms=entry.observed_at_epoch_ms,
            expires_at_epoch_ms=entry.expires_at_epoch_ms,
        )


__all__ = ["FeatureStateEntry", "FeatureStatePool"]
