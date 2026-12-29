from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

from ...prompts.expression_intensity import build_expression_intensity
from ...protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION
from ..provider_contract import expression_record
from .normalizer import BODY_FEATURE_ROTATIONS, BodyMotionFeatureTrack
from .service_client import (
    ARDY_ANGLE_REFERENCE_DEGREES,
    ARDY_FRAME_COUNT,
    normalize_ardy_angle_mapping_scale,
)

MAX_ARDY_FACE_STEPS = ARDY_FRAME_COUNT
MAX_ARDY_MOTION_STEPS = ARDY_FRAME_COUNT + MAX_ARDY_FACE_STEPS
MIN_TEXT_DURATION_MS = 800
MAX_TEXT_DURATION_MS = 15_000
BODY_CURVE_SIMPLIFICATION_TOLERANCE = 0.025


def build_ardy_motion_intent(
    *,
    profile: Mapping[str, Any],
    body_features: BodyMotionFeatureTrack | None,
    face_steps: Sequence[Mapping[str, Any]],
    angle_mapping_scale: float = 1.0,
    tendency: Mapping[str, Any] | None = None,
    expression_intensity_settings: Mapping[str, Any] | None = None,
    expression_intensity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project ARDY and face output into the existing semantic motion contract."""
    normalized_angle_mapping_scale = normalize_ardy_angle_mapping_scale(
        angle_mapping_scale
    )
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

    face_duration = sum(
        _positive_int(step.get("ms"), "ardy_face_step_ms_invalid")
        for step in face_steps
    )
    source_duration = max(2000, face_duration)
    face_elapsed = 0
    face_events: list[tuple[int, Mapping[str, Any]]] = []
    for step in face_steps:
        face_elapsed += _positive_int(step.get("ms"), "ardy_face_step_ms_invalid")
        values = {axis_id: value for axis_id, value in step.items() if axis_id != "ms"}
        face_events.append(
            (round(face_elapsed / face_duration * source_duration), values)
        )

    body_tracks: dict[str, tuple[float, ...]] = {}
    body_frame_count = 0
    if body_features is not None:
        body_frame_count = _positive_int(
            body_features.frame_count,
            "ardy_body_feature_frame_count_invalid",
        )
        for axis_id in body_axis_ids:
            angle_values = body_features.values_degrees.get(axis_id)
            if not angle_values or len(angle_values) != body_frame_count:
                continue
            semantic_values: list[float] = []
            for raw_angle in angle_values:
                angle = float(raw_angle)
                if not math.isfinite(angle):
                    raise ValueError("ardy_body_feature_non_finite")
                semantic_values.append(
                    _angle_to_semantic_value(
                        angle,
                        axes[axis_id],
                        normalized_angle_mapping_scale,
                    )
                )
            body_tracks[axis_id] = tuple(semantic_values)

    if not body_tracks and not face_events:
        raise ValueError("ardy_motion_intent_has_no_axes")

    body_keyframes = _select_body_keyframes(body_tracks, axes)
    body_events = (
        {
            round((index + 1) * source_duration / body_frame_count): index
            for index in body_keyframes
        }
        if body_tracks
        else {}
    )
    event_times = sorted(
        set(body_events).union(event_time for event_time, _ in face_events)
    )

    active_face: dict[str, float] = {}
    active_body: dict[str, float] = {}
    event_index = 0
    previous_time_ms = 0
    flat_steps: list[dict[str, Any]] = []
    for time_ms in event_times:
        while event_index < len(face_events) and face_events[event_index][0] <= time_ms:
            active_face.update(face_events[event_index][1])
            event_index += 1
        frame_index = body_events.get(time_ms)
        if frame_index is not None:
            for axis_id, values in body_tracks.items():
                active_body[axis_id] = values[frame_index]
        axis_values = {**active_face, **active_body}
        flat_steps.append({"ms": time_ms - previous_time_ms, **axis_values})
        previous_time_ms = time_ms

    motion_steps = expression_record(
        flat_steps,
        max_steps=MAX_ARDY_MOTION_STEPS,
    )["motion_steps"]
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


def _select_body_keyframes(
    tracks: Mapping[str, Sequence[float]],
    axes: Mapping[str, Mapping[str, Any]],
) -> list[int]:
    if not tracks:
        return []
    frame_count = len(next(iter(tracks.values())))
    if frame_count <= 0:
        return []
    if any(len(values) != frame_count for values in tracks.values()):
        raise ValueError("ardy_body_feature_frame_count_invalid")

    spans: dict[str, float] = {}
    for axis_id in tracks:
        value_range = axes[axis_id].get("value_range")
        if (
            not isinstance(value_range, Sequence)
            or len(value_range) != 2
            or not all(
                isinstance(value, (int, float)) and math.isfinite(float(value))
                for value in value_range
            )
        ):
            raise ValueError("ardy_profile_body_axis_range_invalid")
        spans[axis_id] = max(
            abs(float(value_range[1]) - float(value_range[0])),
            1e-6,
        )

    selected = {0}
    if frame_count == 1:
        return [0]

    for axis_id, values in tracks.items():
        threshold = spans[axis_id] * 0.005
        if any(
            abs(values[index + 1] - values[index]) > threshold
            for index in range(frame_count - 1)
        ):
            selected.add(frame_count - 1)

        direction = 0
        for index in range(frame_count - 1):
            delta = values[index + 1] - values[index]
            next_direction = 1 if delta > threshold else -1 if delta < -threshold else 0
            if next_direction and direction and next_direction != direction:
                selected.add(index)
            if next_direction:
                direction = next_direction

    # Preserve significant reversals first, then retain bends that linear
    # interpolation would flatten beyond the normalized curve tolerance.
    def add_curve_points(left: int, right: int) -> None:
        if right - left <= 1:
            return
        split_index = -1
        greatest_error = BODY_CURVE_SIMPLIFICATION_TOLERANCE
        for index in range(left + 1, right):
            fraction = (index - left) / (right - left)
            error = max(
                abs(
                    values[index]
                    - (values[left] + (values[right] - values[left]) * fraction)
                )
                / spans[axis_id]
                for axis_id, values in tracks.items()
            )
            if error > greatest_error:
                greatest_error = error
                split_index = index
        if split_index >= 0:
            selected.add(split_index)
            add_curve_points(left, split_index)
            add_curve_points(split_index, right)

    anchors = sorted(selected)
    for left, right in pairwise(anchors):
        add_curve_points(left, right)
    return sorted(selected)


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


def _angle_to_semantic_value(
    angle: float,
    axis: Mapping[str, Any],
    angle_mapping_scale: float,
) -> float:
    neutral = axis.get("neutral", 50.0)
    value_range = axis.get("value_range", [0.0, 100.0])
    if (
        isinstance(neutral, bool)
        or not isinstance(neutral, (int, float))
        or not isinstance(value_range, Sequence)
        or len(value_range) != 2
    ):
        raise ValueError("ardy_profile_body_axis_range_invalid")
    lower = float(value_range[0])
    upper = float(value_range[1])
    neutral_value = float(neutral)
    if (
        not math.isfinite(lower)
        or not math.isfinite(upper)
        or not math.isfinite(neutral_value)
        or lower >= upper
        or not lower <= neutral_value <= upper
    ):
        raise ValueError("ardy_profile_body_axis_range_invalid")

    # ARDY's source angle is mapped across the complete semantic axis range.
    # strong_range is an LLM intensity guide; it must not reduce the physical
    # motion span produced by a valid ARDY body rotation.
    scaled_angle = angle * angle_mapping_scale
    side = 1.0 if scaled_angle >= 0 else -1.0
    target = upper if side > 0 else lower
    profile_span = abs(target - neutral_value)
    fraction = min(abs(scaled_angle) / ARDY_ANGLE_REFERENCE_DEGREES, 1.0)
    output = neutral_value + side * profile_span * fraction
    return max(lower, min(upper, output))
