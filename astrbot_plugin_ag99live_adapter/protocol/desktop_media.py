from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SCHEMA = "ag99live.desktop_media.v1"
MEDIA_STATES = frozenset({"playing", "paused", "stopped", "unknown"})
UNAVAILABLE_REASONS = frozenset({"no_active_session", "source_unavailable"})
MAX_TEXT_LENGTH = 512
MAX_TRACK_ID_LENGTH = 1024
MAX_POSITION_MS = 7 * 24 * 60 * 60 * 1000


def normalize_media_state(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise TypeError("desktop_media_payload_invalid")
    if payload.get("schema_version") != SCHEMA:
        raise ValueError("desktop_media_schema_invalid")

    state = payload.get("state")
    if not isinstance(state, str):
        raise TypeError("desktop_media_state_invalid")
    if state not in MEDIA_STATES:
        raise ValueError("desktop_media_state_invalid")
    available = payload.get("available")
    if not isinstance(available, bool):
        raise TypeError("desktop_media_available_invalid")
    unavailable_reason = payload.get("unavailable_reason")
    if unavailable_reason is not None and not isinstance(unavailable_reason, str):
        raise TypeError("desktop_media_unavailable_reason_invalid")
    if available:
        if unavailable_reason is not None:
            raise ValueError("desktop_media_unavailable_reason_invalid")
    elif unavailable_reason not in UNAVAILABLE_REASONS:
        raise ValueError("desktop_media_unavailable_reason_invalid")

    session_id = _optional_text(payload.get("session_id"), "session_id")
    track_raw = payload.get("track")
    track: dict[str, str] | None = None
    if track_raw is not None:
        if not isinstance(track_raw, Mapping):
            raise TypeError("desktop_media_track_invalid")
        track = {}
        for key in ("id", "title", "artist", "album"):
            value = _optional_text(track_raw.get(key), f"track_{key}")
            if value:
                track[key] = value
        if not track:
            track = None

    position_ms = _optional_non_negative_int(payload.get("position_ms"), "position_ms")
    duration_ms = _optional_non_negative_int(payload.get("duration_ms"), "duration_ms")
    observed_at_epoch_ms = payload.get("observed_at_epoch_ms")
    if type(observed_at_epoch_ms) is not int:
        raise TypeError("desktop_media_observed_at_invalid")
    if observed_at_epoch_ms < 0 or observed_at_epoch_ms > 9_007_199_254_740_991:
        raise ValueError("desktop_media_observed_at_invalid")

    if not available:
        state = "unknown"
        track = None
        position_ms = None
        duration_ms = None

    return {
        "schema_version": SCHEMA,
        "available": available,
        "unavailable_reason": unavailable_reason,
        "state": state,
        "session_id": session_id,
        "track": track,
        "position_ms": position_ms,
        "duration_ms": duration_ms,
        "observed_at_epoch_ms": observed_at_epoch_ms,
    }


def validate_media_state(payload: Mapping[str, Any]) -> None:
    normalize_media_state(payload)


def media_identity(state: Mapping[str, Any]) -> tuple[str, ...]:
    track = state.get("track")
    if isinstance(track, Mapping):
        track_id = str(track.get("id") or "").strip()
        if track_id:
            return ("id", str(state.get("session_id") or ""), track_id)
        return (
            "metadata",
            str(state.get("session_id") or ""),
            str(track.get("title") or "").strip(),
            str(track.get("artist") or "").strip(),
            str(track.get("album") or "").strip(),
        )
    return ("session", str(state.get("session_id") or ""))


def _optional_text(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"desktop_media_{field_name}_invalid")
    value = value.strip()
    if len(value) > (
        MAX_TRACK_ID_LENGTH
        if field_name in {"id", "track_id"}
        else MAX_TEXT_LENGTH
    ):
        raise ValueError(f"desktop_media_{field_name}_too_long")
    return value or None


def _optional_non_negative_int(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise TypeError(f"desktop_media_{field_name}_invalid")
    if value < 0 or value > MAX_POSITION_MS:
        raise ValueError(f"desktop_media_{field_name}_invalid")
    return value


__all__ = [
    "MEDIA_STATES",
    "SCHEMA",
    "UNAVAILABLE_REASONS",
    "media_identity",
    "normalize_media_state",
    "validate_media_state",
]
