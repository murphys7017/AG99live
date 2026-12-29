from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from ...prompts.expression_intensity import build_expression_intensity
from ...protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION
from ..provider_contract import expression_record
from .normalizer import BODY_FEATURE_ROTATIONS, BodyMotionFeatureTrack

MAX_MOTION_STEPS = 8
REFERENCE_ANGLE_DEGREES = 45.0
MIN_TEXT_DURATION_MS = 800
MAX_TEXT_DURATION_MS = 15_000


def build_ardy_motion_intent(
    *,
    profile: Mapping[str, Any],
    body_features: BodyMotionFeatureTrack | None,
    face_steps: Sequence[Mapping[str, Any]],
    tendency: Mapping[str, Any] | None = None,
    expression_intensity_settings: Mapping[str, Any] | None = None,
    expression_intensity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project ARDY and face output into the existing semantic motion contract."""
    axes = {
        str(axis.get("id")): axis
        for axis in profile.get("axes", [])
        if isinstance(axis, Mapping) and axis.get("id")
    }
    body_axis_ids = [
        axis_id
        for axis_id in BODY_FEATURE_ROTATIONS
        if axis_id in axes
        and axes[axis_id].get("control_role") in {"primary", "hint"}
        and any(
            isinstance(binding, Mapping)
            and isinstance(binding.get("default_weight"), (int, float))
            and binding.get("default_weight", 0) > 0
            for binding in axes[axis_id].get("parameter_bindings", [])
        )
    ]
    if not body_axis_ids and not face_steps:
        raise ValueError("ardy_motion_intent_has_no_axes")

    face_duration = sum(_positive_int(step.get("ms"), "ardy_face_step_ms_invalid") for step in face_steps)
    source_duration = max(2000, face_duration)
    step_count = MAX_MOTION_STEPS
    flat_steps: list[dict[str, Any]] = []
    face_elapsed = 0
    face_events: list[tuple[int, Mapping[str, Any]]] = []
    for step in face_steps:
        face_elapsed += _positive_int(step.get("ms"), "ardy_face_step_ms_invalid")
        values = {axis_id: value for axis_id, value in step.items() if axis_id != "ms"}
        face_events.append((round(face_elapsed / face_duration * source_duration), values))

    active_face: dict[str, float] = {}
    event_index = 0
    previous_time_ms = 0
    for index in range(step_count):
        time_ms = min(source_duration, round((index + 1) * source_duration / step_count))
        while event_index < len(face_events) and face_events[event_index][0] <= time_ms:
            active_face.update(face_events[event_index][1])
            event_index += 1
        axis_values = dict(active_face)
        if body_features is not None:
            frame_index = min(
                body_features.frame_count - 1,
                round(index * (body_features.frame_count - 1) / (step_count - 1)),
            )
            for axis_id in body_axis_ids:
                angle_values = body_features.values_degrees.get(axis_id)
                if not angle_values or len(angle_values) != body_features.frame_count:
                    continue
                angle = float(angle_values[frame_index])
                if not math.isfinite(angle):
                    raise ValueError("ardy_body_feature_non_finite")
                axis_values[axis_id] = _angle_to_semantic_value(angle, axes[axis_id])
        flat_steps.append({"ms": time_ms - previous_time_ms, **axis_values})
        previous_time_ms = time_ms

    motion_steps = expression_record(flat_steps)["motion_steps"]
    return {
        "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
        "profile_id": profile.get("profile_id"),
        "profile_revision": profile.get("revision"),
        "model_id": profile.get("model_id"),
        "mode": "expressive",
        "intent_tags": ["ardy_body_motion"],
        "motion_steps": motion_steps,
        "expression_intensity": dict(expression_intensity or build_expression_intensity(
            tendency or {}, expression_intensity_settings,
        )),
    }


def _positive_int(value: Any, reason: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(reason)
    return value


def estimate_ardy_text_duration_ms(text: str) -> int:
    """Estimate speech length for ARDY when no synthesized audio is available."""
    normalized = text.strip()
    if not normalized:
        return MIN_TEXT_DURATION_MS
    cjk_count = sum("\u3400" <= char <= "\u9fff" for char in normalized)
    latin_words = sum(
        1 for token in normalized.split()
        if any(char.isalpha() or char.isdigit() for char in token)
    )
    punctuation_pauses = sum(char in "，。！？；：,.!?;:" for char in normalized)
    seconds = cjk_count / 4.2 + latin_words / 2.8 + punctuation_pauses * 0.18
    return max(MIN_TEXT_DURATION_MS, min(MAX_TEXT_DURATION_MS, round(seconds * 1000)))


def _angle_to_semantic_value(angle: float, axis: Mapping[str, Any]) -> float:
    neutral = axis.get("neutral", 50.0)
    value_range = axis.get("value_range", [0.0, 100.0])
    strong_range = axis.get("strong_range", value_range)
    if (
        isinstance(neutral, bool)
        or not isinstance(neutral, (int, float))
        or not isinstance(value_range, Sequence)
        or len(value_range) != 2
        or not isinstance(strong_range, Sequence)
        or len(strong_range) != 2
    ):
        raise ValueError("ardy_profile_body_axis_range_invalid")
    side = 1.0 if angle >= 0 else -1.0
    target = float(strong_range[1] if side > 0 else strong_range[0])
    profile_span = abs(target - float(neutral))
    fraction = min(abs(angle) / REFERENCE_ANGLE_DEGREES, 1.0)
    output = float(neutral) + side * profile_span * fraction
    return max(float(value_range[0]), min(float(value_range[1]), output))
