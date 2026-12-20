"""Strict output.audio_features.v1 construction and payload validation."""

from __future__ import annotations

import math
from typing import Any

from .constants import SOURCE_ADAPTER, TYPE_OUTPUT_AUDIO_FEATURES
from .parser import build_message_envelope

AUDIO_FEATURES_SCHEMA_VERSION = "ag99.audio_features.v1"
FRAME_HOP_MS = 1000.0 / 30.0
MAX_AUDIO_FEATURE_FRAMES = 120
MAX_AUDIO_FEATURE_SEQUENCE = 2**53 - 1
MAX_AUDIO_FEATURE_REASON_LENGTH = 512
_FRAME_KEYS = frozenset(
    {
        "frame_index",
        "t_ms",
        "voiced",
        "speech_energy",
        "speech_emphasis",
        "lip_sync_intensity",
        "mouth_round",
        "mouth_wide",
        "speech_head_gain",
        "speech_body_gain",
        "posture_phase",
        "posture_strength",
    }
)
_ROOT_KEYS = frozenset(
    {
        "schema_version",
        "sequence",
        "stream_id",
        "feature_seq",
        "frame_hop_ms",
        "status",
        "final",
        "frames",
        "reason",
    }
)


def build_output_audio_features(
    *,
    turn_id: str,
    message_id: str,
    sequence: int,
    stream_id: str,
    feature_seq: int,
    frames: list[dict[str, Any]],
    final: bool,
    status: str = "ready",
    reason: str = "",
) -> dict[str, Any]:
    """Build a validated JSON feature batch bound to one output segment."""
    payload = {
        "schema_version": AUDIO_FEATURES_SCHEMA_VERSION,
        "sequence": sequence,
        "stream_id": stream_id,
        "feature_seq": feature_seq,
        "frame_hop_ms": FRAME_HOP_MS,
        "status": status,
        "final": final,
        "frames": frames,
        "reason": reason,
    }
    validate_audio_features_payload(
        payload,
        expected_turn_id=turn_id,
        expected_message_id=message_id,
        envelope_turn_id=turn_id,
        envelope_message_id=message_id,
    )
    return build_message_envelope(
        TYPE_OUTPUT_AUDIO_FEATURES,
        source=SOURCE_ADAPTER,
        turn_id=turn_id,
        message_id=message_id,
        payload=payload,
    )


def validate_audio_features_payload(
    payload: Any,
    *,
    expected_turn_id: str | None = None,
    expected_message_id: str | None = None,
    envelope_turn_id: str | None = None,
    envelope_message_id: str | None = None,
) -> None:
    if not isinstance(payload, dict) or set(payload) != _ROOT_KEYS:
        raise ValueError("audio_features_payload_keys_invalid")
    if payload["schema_version"] != AUDIO_FEATURES_SCHEMA_VERSION:
        raise ValueError("audio_features_schema_version_invalid")
    _require_identity(expected_turn_id, "turn_id")
    _require_identity(expected_message_id, "message_id")
    _require_identity(envelope_turn_id, "envelope_turn_id")
    _require_identity(envelope_message_id, "envelope_message_id")
    if expected_turn_id != envelope_turn_id:
        raise ValueError("audio_features_turn_id_mismatch")
    if expected_message_id != envelope_message_id:
        raise ValueError("audio_features_message_id_mismatch")
    _require_bounded_integer(payload["sequence"], "sequence")
    _require_identity(payload["stream_id"], "stream_id")
    _require_bounded_integer(payload["feature_seq"], "feature_seq")
    if not _is_number(payload["frame_hop_ms"]) or not math.isclose(
        payload["frame_hop_ms"],
        FRAME_HOP_MS,
        rel_tol=0.0,
        abs_tol=1e-6,
    ):
        raise ValueError("audio_features_frame_hop_invalid")
    if not isinstance(payload["status"], str) or payload["status"] not in {
        "ready",
        "unavailable",
        "failed",
    }:
        raise ValueError("audio_features_status_invalid")
    if type(payload["final"]) is not bool:
        raise ValueError("audio_features_final_invalid")
    reason = payload["reason"]
    if (
        not isinstance(reason, str)
        or len(reason.encode("utf-8")) > MAX_AUDIO_FEATURE_REASON_LENGTH
    ):
        raise ValueError("audio_features_reason_invalid")
    frames = payload["frames"]
    if not isinstance(frames, list) or len(frames) > MAX_AUDIO_FEATURE_FRAMES:
        raise ValueError("audio_features_frames_invalid")
    if payload["status"] == "ready":
        if reason:
            raise ValueError("audio_features_ready_reason_invalid")
    elif frames or not payload["final"] or not reason:
        raise ValueError("audio_features_terminal_status_invalid")

    previous_index: int | None = None
    previous_time = -1.0
    for frame in frames:
        _validate_frame(frame)
        frame_index = frame["frame_index"]
        timestamp = frame["t_ms"]
        if previous_index is not None and frame_index != previous_index + 1:
            raise ValueError("audio_features_frame_index_not_contiguous")
        expected_time = frame_index * FRAME_HOP_MS
        if not math.isclose(timestamp, expected_time, rel_tol=0.0, abs_tol=1e-6):
            raise ValueError("audio_features_timestamp_invalid")
        if timestamp <= previous_time:
            raise ValueError("audio_features_timestamp_not_increasing")
        previous_index = frame_index
        previous_time = timestamp


def _validate_frame(frame: Any) -> None:
    if not isinstance(frame, dict) or set(frame) != _FRAME_KEYS:
        raise ValueError("audio_features_frame_keys_invalid")
    _require_bounded_integer(frame["frame_index"], "frame_index")
    if not _is_number(frame["t_ms"]) or frame["t_ms"] < 0:
        raise ValueError("audio_features_timestamp_invalid")
    if type(frame["voiced"]) is not bool:
        raise ValueError("audio_features_voiced_invalid")
    for name in (
        "speech_energy",
        "speech_emphasis",
        "lip_sync_intensity",
        "mouth_round",
        "mouth_wide",
        "speech_head_gain",
        "speech_body_gain",
        "posture_strength",
    ):
        if not _is_number(frame[name]) or not 0.0 <= frame[name] <= 1.0:
            raise ValueError(f"audio_features_{name}_invalid")
    if (
        not _is_number(frame["posture_phase"])
        or not 0.0 <= frame["posture_phase"] < 2 * math.pi
    ):
        raise ValueError("audio_features_posture_phase_invalid")


def _require_identity(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"audio_features_{name}_invalid")


def _require_bounded_integer(value: Any, name: str) -> None:
    if type(value) is not int or not 0 <= value <= MAX_AUDIO_FEATURE_SEQUENCE:
        raise ValueError(f"audio_features_{name}_invalid")


def _is_number(value: Any) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
    )
