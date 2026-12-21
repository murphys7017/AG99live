"""Pure Adapter-side speech gesture track compilation.

The public entry point accepts a compiled parameter plan, compiled semantic
steps, a VoiceFollowingProfile, and the same text/cue/timing identity used by
the frontend compiler. It returns modulation payloads keyed by parameter ID.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
import re
from typing import Any

from ...protocol.schema_versions import VOICE_FOLLOWING_PROFILE_SCHEMA_VERSION

_PRESET_MAGNITUDE_RANGE: dict[str, tuple[float, float]] = {
    "calm_explain": (0.48, 0.72),
    "lively_chat": (0.70, 0.98),
    "gentle_support": (0.38, 0.62),
    "emphatic": (0.78, 1.00),
}
_PRESET_CHANNELS: dict[str, tuple[str, ...]] = {
    "calm_explain": (
        "head_roll", "head_yaw", "head_pitch", "body_roll", "body_yaw",
    ),
    "lively_chat": (
        "head_roll", "head_yaw", "head_pitch", "body_roll", "body_yaw",
    ),
    "gentle_support": (
        "head_roll", "head_yaw", "head_pitch", "body_roll", "body_yaw",
    ),
    "emphatic": (
        "head_pitch", "head_yaw", "head_roll", "body_yaw", "body_roll",
        "body_pitch",
    ),
}
_HESITATION_INTENT_PATTERN = re.compile(
    r"hesitat|ponder|uncertain|pause|think|犹豫|迟疑|斟酌|思考|停顿",
    re.IGNORECASE,
)
_HESITATION_TRANSITION_PATTERN = re.compile(
    r"^(?:但是|不过|然而|可是|其实|只是|反而|but\b|however\b|though\b|well\b)",
    re.IGNORECASE,
)
_SPEECH_CUE_KINDS = frozenset(
    {"breath", "sigh", "laugh", "chuckle", "hesitate", "emphasis"}
)
_MAX_MOTION_DURATION_MS = 15_000


def segment_assistant_text(text: str) -> list[dict[str, Any]]:
    """Split assistant text into the phrase slots used by speech scheduling."""

    if not text:
        return [_create_phrase("", "none", 0)]

    phrases: list[dict[str, Any]] = []
    buffer = ""
    source_phrase_index = 0
    characters = list(text)
    for index, character in enumerate(characters):
        buffer += character
        ascii_ellipsis = (
            character == "."
            and index >= 2
            and characters[index - 1] == "."
            and characters[index - 2] == "."
        )
        ascii_dash = (
            character == "-"
            and index >= 1
            and characters[index - 1] == "-"
        )
        boundary = (
            "soft"
            if ascii_ellipsis or ascii_dash
            else _resolve_phrase_boundary(character)
        )
        if boundary == "none":
            continue
        _append_split_phrase(phrases, buffer, boundary, source_phrase_index)
        buffer = ""
        source_phrase_index += 1
    _append_split_phrase(phrases, buffer, "none", source_phrase_index)
    return phrases or [_create_phrase("", "none", 0)]


def apply_speech_cues_to_phrases(
    phrases: Sequence[Mapping[str, Any]],
    cues: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply cue emphasis and map source phrase indices to split phrase slots."""

    next_phrases = [dict(phrase) for phrase in phrases]
    mappings: list[dict[str, Any]] = []
    for cue_index, cue in enumerate(cues or ()):
        kind = _get(cue, "kind")
        source_phrase_index = _get(cue, "phrase_index", "phraseIndex")
        position = _get(cue, "position")
        if (
            kind not in _SPEECH_CUE_KINDS
            or type(source_phrase_index) is not int
            or position not in {"before", "after"}
        ):
            raise ValueError(f"speech_cue_invalid:{cue_index}")

        target_indices = [
            int(phrase["index"])
            for phrase in next_phrases
            if phrase["source_phrase_index"] == source_phrase_index
        ]
        if not target_indices:
            mappings.append(
                {
                    "cue_index": cue_index,
                    "kind": kind,
                    "source_phrase_index": source_phrase_index,
                    "position": position,
                    "target_phrase_indices": [],
                    "status": "ignored",
                    "reason": "speech_cue_source_phrase_not_found",
                }
            )
            continue

        multiplier = {
            "laugh": 1.12,
            "chuckle": 1.08,
            "emphasis": 1.08,
        }.get(kind, 1.0)
        if multiplier != 1:
            target_set = set(target_indices)
            for phrase in next_phrases:
                if phrase["index"] in target_set:
                    phrase["emphasis"] = min(
                        1.24,
                        phrase["emphasis"] * multiplier,
                    )
        mappings.append(
            {
                "cue_index": cue_index,
                "kind": kind,
                "source_phrase_index": source_phrase_index,
                "position": position,
                "target_phrase_indices": target_indices,
                "status": "mapped",
                "reason": (
                    "speech_cue_hesitation_candidate"
                    if kind in {"breath", "sigh", "hesitate"}
                    else "speech_cue_phrase_emphasis"
                ),
            }
        )
    return next_phrases, mappings


def compile_semantic_step_slots(
    steps: Sequence[Mapping[str, Any]] | None,
    duration_ms: int,
) -> list[dict[str, int | float]]:
    """Normalize compiled windows or compile weighted steps into time slots."""

    if not steps:
        return []
    if (
        not _is_int(duration_ms)
        or duration_ms <= 0
        or duration_ms > _MAX_MOTION_DURATION_MS
    ):
        raise ValueError("performance_schedule_duration_invalid")

    if all(
        _get(step, "start_ms", "startMs") is not None
        and _get(step, "end_ms", "endMs") is not None
        for step in steps
    ):
        slots = []
        for index, step in enumerate(steps):
            start = _get(step, "start_ms", "startMs")
            end = _get(step, "end_ms", "endMs")
            weight = _duration_weight(step)
            if not _is_int(start) or not _is_int(end):
                raise ValueError("performance_schedule_sequence_window_invalid")
            slots.append(_step_slot(index, weight, start, end, duration_ms))
        _validate_step_slots(slots, duration_ms)
        return slots

    has_window = _get(steps[0], "window") is not None
    if any((_get(step, "window") is not None) != has_window for step in steps):
        raise ValueError("performance_schedule_sequence_shape_invalid")

    if has_window:
        slots: list[dict[str, int | float]] = []
        for index, step in enumerate(steps):
            window = _get(step, "window")
            if not isinstance(window, Mapping):
                raise ValueError("performance_schedule_sequence_window_invalid")
            start = _get(window, "start_ms", "startMs")
            length = _get(window, "duration_ms", "durationMs")
            if not _is_int(start) or not _is_int(length):
                raise ValueError("performance_schedule_sequence_window_invalid")
            end = start + length
            slots.append(
                _step_slot(index, _duration_weight(step), start, end, duration_ms)
            )
        _validate_step_slots(slots, duration_ms)
        return slots

    weights = [_duration_weight(step) for step in steps]
    if any(not _is_int(weight) or not 1 <= weight <= 3 for weight in weights):
        raise ValueError("performance_schedule_sequence_shape_invalid")
    start_times = _resolve_step_start_times(weights, duration_ms)
    slots = [
        _step_slot(
            index,
            weight,
            start,
            start_times[index + 1] if index + 1 < len(start_times) else duration_ms,
            duration_ms,
        )
        for index, (weight, start) in enumerate(zip(weights, start_times))
    ]
    _validate_step_slots(slots, duration_ms)
    return slots


def estimate_phrase_step_alignments(
    phrases: Sequence[Mapping[str, Any]],
    semantic_steps: Sequence[Mapping[str, Any]],
    duration_ms: int,
) -> list[dict[str, Any]]:
    """Estimate phrase-to-step ownership by the frontend overlap rule."""

    alignments: list[dict[str, Any]] = []
    for phrase in phrases:
        phrase_start = float(phrase["start_ratio"]) * duration_ms
        phrase_end = float(phrase["end_ratio"]) * duration_ms
        phrase_duration = phrase_end - phrase_start
        overlaps: list[tuple[Mapping[str, Any], float]] = []
        for step in semantic_steps:
            overlap = min(phrase_end, _step_end(step)) - max(
                phrase_start,
                _step_start(step),
            )
            if overlap > 0:
                overlaps.append((step, overlap))
        primary_index = -1
        primary_overlap = -1.0
        for step, overlap in overlaps:
            if overlap > primary_overlap:
                primary_index = int(step["index"])
                primary_overlap = overlap
        for step, overlap in overlaps:
            step_duration = _step_end(step) - _step_start(step)
            alignments.append(
                {
                    "kind": "estimated_time_overlap",
                    "phrase_index": phrase["index"],
                    "step_index": step["index"],
                    "overlap_ratio": overlap / duration_ms,
                    "phrase_coverage_ratio": overlap / phrase_duration,
                    "step_coverage_ratio": overlap / step_duration,
                    "primary_for_phrase": step["index"] == primary_index,
                }
            )
    return alignments


def hash_performance_identity(value: str) -> int:
    """Return the unsigned UTF-16 FNV-1a hash used by the frontend."""

    encoded = value.encode("utf-16-le", errors="surrogatepass")
    result = 2166136261
    for index in range(0, len(encoded), 2):
        code_unit = encoded[index] | (encoded[index + 1] << 8)
        result = ((result ^ code_unit) * 16777619) & 0xFFFFFFFF
    return result


def performance_unit_interval(seed: int) -> float:
    return (seed & 0xFFFFFFFF) / 0xFFFFFFFF


def resolve_speech_gesture_preset(semantic_plan: Mapping[str, Any]) -> str:
    hint = _get(
        semantic_plan,
        "performance_curve_hint",
        "performanceCurveHint",
    )
    if isinstance(hint, Mapping):
        energy = _get(hint, "energy")
        family = _get(hint, "curve_family", "curveFamily")
        if energy == "high" or family == "pulse_then_settle":
            return "emphatic"
        if energy in {"calm", "low"} or family == "soft_breathe":
            return "gentle_support"
        if energy == "teasing":
            return "lively_chat"

    labels = [
        _get(semantic_plan, "emotion_label", "emotionLabel") or "",
        *(_get(semantic_plan, "intent_tags", "intentTags") or ()),
    ]
    text = " ".join(str(label) for label in labels).lower()
    if re.search(r"(?:\b(?:surprised?|angry|excited?)\b|惊讶|生气|强调|激动)", text):
        return "emphatic"
    if re.search(
        r"(?:\b(?:comfort|soothing?|gentle|sad|tired)\b|安抚|温柔|理解|低落|悲伤|疲惫)",
        text,
    ):
        return "gentle_support"
    if re.search(
        r"(?:\b(?:happy|joyful?|playful|teasing)\b|开心|高兴|愉快|调皮|可爱)",
        text,
    ):
        return "lively_chat"
    if re.search(r"(?:\b(?:explain|thinking?|serious)\b|说明|解释|思考|认真)", text):
        return "calm_explain"
    return "calm_explain"


def select_speech_gesture_channels(
    voice_following_profile: Mapping[str, Any],
    preset: str,
    lateral_family: str,
    duration_ms: int,
) -> list[dict[str, Any]]:
    """Select ordered head/body channels using the frontend preset policy."""

    channels = voice_following_profile.get("channels")
    if not isinstance(channels, Mapping) or preset not in _PRESET_CHANNELS:
        return []
    available = [
        channel
        for name in _PRESET_CHANNELS[preset]
        if (channel := channels.get(name)) is not None
        and _is_usable_channel(channel)
        and channel["follow_delay_ms"] <= duration_ms - 220
    ]
    head = [channel for channel in available if channel["layer"] == "head"]
    body = [channel for channel in available if channel["layer"] == "body"]
    lateral_head = [
        channel
        for channel in head
        if "yaw" in channel["channel"] or "roll" in channel["channel"]
    ]
    lateral_body = [
        channel
        for channel in body
        if "yaw" in channel["channel"] or "roll" in channel["channel"]
    ]
    requested_available = any(
        lateral_family in channel["channel"] for channel in lateral_head
    )
    effective_family = lateral_family
    if not requested_available:
        effective_family = (
            _channel_lateral_family(lateral_head[0] if lateral_head else (
                lateral_body[0] if lateral_body else None
            ))
            or lateral_family
        )
    primary_head = next(
        (channel for channel in lateral_head if effective_family in channel["channel"]),
        None,
    )
    secondary_head = next(
        (channel for channel in lateral_head if effective_family not in channel["channel"]),
        None,
    )
    selected: list[dict[str, Any]] = []
    if preset == "emphatic":
        pitch = next(
            (channel for channel in head if "pitch" in channel["channel"]),
            None,
        )
        if pitch:
            selected.append(pitch)
    if primary_head:
        selected.append(primary_head)
    if preset == "lively_chat" and len(selected) < 2 and secondary_head:
        selected.append(secondary_head)
    if not selected:
        fallback = secondary_head or (head[0] if head else None)
        if fallback:
            selected.append(fallback)

    body_lateral = next(
        (channel for channel in body if effective_family in channel["channel"]),
        None,
    )
    if body_lateral:
        selected.append(body_lateral)
    elif not lateral_head and body:
        selected.append(body[0])
    return selected


def compile_speech_track_timing(
    *,
    phrases: Sequence[Mapping[str, Any]],
    hesitation_windows: Sequence[Mapping[str, Any]],
    semantic_axis_id: str,
    semantic_group: str,
    channel_id: str,
    layer: str,
    follow_delay_ms: int,
    preset: str,
    duration_ms: int,
    sampling_identity: Mapping[str, str] | None = None,
    resolve_initial_direction: Any = None,
) -> list[dict[str, Any]]:
    """Compile local modulation points for one selected speech channel."""

    active_duration = duration_ms - follow_delay_ms
    if (
        not semantic_axis_id
        or not channel_id
        or not _is_int(follow_delay_ms)
        or follow_delay_ms < 0
        or active_duration <= 0
        or layer not in {"head", "body"}
    ):
        raise ValueError(f"performance_schedule_speech_track_invalid:{channel_id}")

    body_layer = layer == "body"
    settle_duration = _clamp_integer(
        _js_round(active_duration * 0.16),
        80,
        160 if body_layer else 180,
    )
    settle_at = active_duration - settle_duration
    intro_ms = _clamp_integer(
        _js_round(active_duration * (0.065 if body_layer else 0.07)),
        18,
        72 if body_layer else 70,
    )
    phrase_limit = _clamp_integer(
        math.ceil(max(1, settle_at - intro_ms) / (260 if body_layer else 180)),
        1,
        6,
    )
    groups = _coalesce_phrases(phrases, phrase_limit)
    phrase_events: list[dict[str, Any]] = []
    previous_at = 0
    identity = sampling_identity or {}
    turn_id = _get(identity, "turn_id", "turnId") or ""
    message_id = _get(identity, "message_id", "messageId") or ""

    for index, phrase in enumerate(groups):
        available = max(1, settle_at - intro_ms)
        window_start = intro_ms + _js_round(phrase["start_ratio"] * available)
        window_end = intro_ms + _js_round(phrase["end_ratio"] * available)
        seed = hash_performance_identity(
            ":".join(
                map(
                    str,
                    (
                        turn_id,
                        message_id,
                        channel_id,
                        preset,
                        index,
                        phrase["text"],
                    ),
                )
            )
        )
        onset_ratio = (
            0.07 + performance_unit_interval(seed) * 0.09
            if body_layer
            else 0.05 + performance_unit_interval(seed) * 0.12
        )
        base_candidate = window_start + _js_round(
            max(1, window_end - window_start) * onset_ratio
        )
        hesitation_delay = _resolve_hesitation_delay(
            hesitation_windows,
            phrase["phrase_indices"],
            follow_delay_ms + base_candidate,
        )
        adjusted_start = window_start + hesitation_delay
        adjusted_end = window_end + hesitation_delay
        local_at = max(base_candidate + hesitation_delay, previous_at + 1)
        effective_end = min(settle_at, adjusted_end)
        if adjusted_start >= settle_at or local_at >= effective_end:
            raise ValueError(
                f"performance_schedule_speech_hesitation_window_exceeded:"
                f"{channel_id}:{index}:{hesitation_delay}"
            )
        phrase_events.append(
            {
                "kind": "speech_phrase",
                "local_at_ms": local_at,
                "window_start_ms": follow_delay_ms + adjusted_start,
                "window_end_ms": follow_delay_ms + effective_end,
                "transition_ms": 0,
                "phrase_indices": list(phrase["phrase_indices"]),
            }
        )
        previous_at = local_at

    for index, event in enumerate(phrase_events):
        local_at = event["local_at_ms"]
        next_at = (
            phrase_events[index + 1]["local_at_ms"]
            if index + 1 < len(phrase_events)
            else settle_at
        )
        budget = max(0, next_at - local_at)
        transition_seed = hash_performance_identity(
            ":".join(
                map(
                    str,
                    (
                        turn_id,
                        message_id,
                        channel_id,
                        "transition",
                        index,
                        active_duration,
                    ),
                )
            )
        )
        transition_ratio = (
            0.42 + performance_unit_interval(transition_seed) * 0.16
            if body_layer
            else 0.28 + performance_unit_interval(transition_seed) * 0.18
        )
        event["transition_ms"] = min(
            budget,
            max(1, _js_round(budget * transition_ratio)),
        )

    points: list[dict[str, Any]] = [
        {"at_ms": 0, "transition_ms": 0, "kind": "speech_start"}
    ]
    previous_direction = 0
    for index, event in enumerate(phrase_events):
        phrase = _build_phrase_group(phrases, event["phrase_indices"])
        phrase_seed = hash_performance_identity(
            ":".join(
                map(
                    str,
                    (
                        turn_id,
                        message_id,
                        preset,
                        index,
                        phrase["text"],
                    ),
                )
            )
        )
        initial_direction = (
            resolve_initial_direction(
                event={
                    **event,
                    "at_ms": follow_delay_ms + event["local_at_ms"],
                },
                phrase_index=index,
            )
            if callable(resolve_initial_direction)
            else 0
        )
        resolved = _resolve_gesture_value(
            channel_id,
            preset,
            phrase["emphasis"],
            phrase_seed,
            previous_direction,
            initial_direction,
        )
        points.append(
            {
                "at_ms": event["local_at_ms"],
                "transition_ms": event["transition_ms"],
                "value": resolved["value"],
                "kind": "speech_phrase",
            }
        )
        previous_direction = resolved["direction"]
    points.append(
        {
            "at_ms": settle_at,
            "transition_ms": settle_duration,
            "kind": "speech_release",
        }
    )
    return points


def resolve_semantic_gesture_direction(
    *,
    semantic_axis_id: str,
    event_window_start_ms: int,
    event_window_end_ms: int,
    event_at_ms: int,
    semantic_steps: Sequence[Mapping[str, Any]],
    plan_axes: Sequence[Mapping[str, Any]],
    plan_parameters: Sequence[Mapping[str, Any]],
) -> int:
    """Resolve the channel direction from mapped plan bindings and step axes."""

    step_index = -1
    greatest_overlap = 0.0
    for index, step in enumerate(semantic_steps):
        overlap = min(event_window_end_ms, _step_end(step)) - max(
            event_window_start_ms,
            _step_start(step),
        )
        if overlap > greatest_overlap:
            step_index = index
            greatest_overlap = overlap
    if step_index < 0:
        step_index = next(
            (
                index
                for index, step in enumerate(semantic_steps)
                if _step_start(step) <= event_at_ms < _step_end(step)
            ),
            -1,
        )

    selected_axis: Mapping[str, Any] | None = None
    if step_index >= 0:
        # Sparse sequence axes remain active until a later step replaces them.
        for index in range(step_index, -1, -1):
            axes = _get(semantic_steps[index], "axes")
            if isinstance(axes, Sequence) and not isinstance(axes, (str, bytes)):
                selected_axis = next(
                    (
                        axis
                        for axis in axes
                        if isinstance(axis, Mapping)
                        and _get(axis, "axis_id", "axisId") == semantic_axis_id
                    ),
                    None,
                )
                if selected_axis is not None:
                    break
    else:
        selected_axis = next(
            (
                axis
                for axis in plan_axes
                if _get(axis, "axis_id", "axisId") == semantic_axis_id
            ),
            None,
        )
    if selected_axis is None:
        return 0

    step_parameters = (
        _get(semantic_steps[step_index], "parameters")
        if step_index >= 0
        else None
    )
    if isinstance(step_parameters, Sequence) and not isinstance(
        step_parameters, (str, bytes)
    ):
        return _direction_from_parameters(semantic_axis_id, step_parameters)

    axis_value = _get(selected_axis, "value")
    neutral_value = _get(selected_axis, "neutral_value", "neutralValue")
    if not _finite_number(axis_value) or not _finite_number(neutral_value):
        return 0
    input_delta = axis_value - neutral_value
    if abs(input_delta) <= 0.001:
        return 0

    direction = 0
    for parameter in plan_parameters:
        if (
            _get(parameter, "axis_id", "axisId") != semantic_axis_id
            or not _finite_number(_get(parameter, "weight"))
            or _get(parameter, "weight") <= 0
        ):
            continue
        input_value = _get(parameter, "input_value", "inputValue")
        target = _get(parameter, "target_value", "targetValue")
        neutral_target = _get(
            parameter,
            "neutral_target_value",
            "neutralTargetValue",
        )
        if not all(_finite_number(value) for value in (input_value, target, neutral_target)):
            continue
        current_input_delta = input_value - neutral_value
        mapped_delta = target - neutral_target
        if abs(current_input_delta) <= 0.001 or abs(mapped_delta) <= 0.001:
            continue
        binding_direction = 1 if mapped_delta * current_input_delta > 0 else -1
        resolved = (1 if input_delta > 0 else -1) * binding_direction
        if direction and direction != resolved:
            return 0
        direction = resolved
    return direction


def compile_speech_pose_tracks(
    semantic_plan: Mapping[str, Any],
    semantic_steps: Sequence[Mapping[str, Any]] | None,
    voice_following_profile: Mapping[str, Any] | None,
    assistant_text: str,
    speech_cues: Sequence[Mapping[str, Any]] | None,
    duration_ms: int,
    sampling_identity: Mapping[str, str] | None = None,
    excluded_axis_ids: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return ``parameter_id -> modulation`` payloads for a compiled plan.

    ``semantic_plan`` must contain the current compiled parameter entries and
    semantic axes. Each sequence step may contain compiled ``axes`` and
    optional ``parameters``. The return values are the exact objects to assign
    to ``parameter_plan.parameters[*].modulation``.
    """

    if (
        not isinstance(voice_following_profile, Mapping)
        or voice_following_profile.get("schema_version")
        != VOICE_FOLLOWING_PROFILE_SCHEMA_VERSION
    ):
        return {}
    if (
        not _is_int(duration_ms)
        or duration_ms <= 0
        or duration_ms > _MAX_MOTION_DURATION_MS
    ):
        raise ValueError("performance_schedule_duration_invalid")
    raw_channels = voice_following_profile.get("channels")
    if not isinstance(raw_channels, Mapping):
        raise ValueError("speech_gesture_channels_invalid")
    invalid_channels = [
        str(_get(channel, "channel") or "unknown_channel")
        for channel in raw_channels.values()
        if not _is_usable_channel(channel)
    ]
    if invalid_channels:
        raise ValueError(
            "speech_gesture_channel_invalid:"
            + ",".join(sorted(set(invalid_channels)))
        )

    plan_parameters = _get(semantic_plan, "parameters")
    plan_axes = _get(semantic_plan, "axes")
    if not isinstance(plan_parameters, Sequence) or isinstance(
        plan_parameters, (str, bytes)
    ):
        raise ValueError("speech_gesture_parameter_plan_invalid")
    if not isinstance(plan_axes, Sequence) or isinstance(plan_axes, (str, bytes)):
        plan_axes = ()

    raw_steps = semantic_steps or ()
    slots = compile_semantic_step_slots(raw_steps, duration_ms)
    resolved_steps = [
        {
            **slot,
            "axes": _get(raw_steps[index], "axes") or (),
            "parameters": _get(raw_steps[index], "parameters"),
        }
        for index, slot in enumerate(slots)
    ]
    text = assistant_text.strip() if isinstance(assistant_text, str) else ""
    phrase_drafts = segment_assistant_text(text)
    total_weight = sum(float(phrase["weight"]) for phrase in phrase_drafts)
    elapsed_weight = 0.0
    phrases: list[dict[str, Any]] = []
    for index, draft in enumerate(phrase_drafts):
        if total_weight > 0:
            start_ratio = elapsed_weight / total_weight
            elapsed_weight += draft["weight"]
            end_ratio = elapsed_weight / total_weight
        else:
            # The frontend's empty-text slot has undefined ratios; use the
            # full audio window so a duration-only speech track stays valid.
            start_ratio, end_ratio = 0.0, 1.0
        phrases.append(
            {
                "index": index,
                **draft,
                "start_ratio": start_ratio,
                "end_ratio": end_ratio,
            }
        )
    if text:
        phrases, cue_mappings = apply_speech_cues_to_phrases(phrases, speech_cues)
    else:
        cue_mappings = []
    alignments = estimate_phrase_step_alignments(phrases, slots, duration_ms)
    hesitation_windows = _compile_hesitation_windows(
        phrases,
        cue_mappings,
        alignments,
        slots,
        duration_ms,
        _get(semantic_plan, "intent_tags", "intentTags") or (),
    )
    preset = resolve_speech_gesture_preset(semantic_plan)
    lateral_family = _resolve_lateral_family(
        preset,
        plan_axes,
        semantic_steps or (),
    )
    selected_channels = select_speech_gesture_channels(
        voice_following_profile,
        preset,
        lateral_family,
        duration_ms,
    )
    if excluded_axis_ids:
        selected_channels = [
            channel
            for channel in selected_channels
            if channel["semantic_axis_id"] not in excluded_axis_ids
        ]
    if not selected_channels:
        return {}

    parameters_by_axis: dict[str, list[Mapping[str, Any]]] = {}
    for parameter in plan_parameters:
        if not isinstance(parameter, Mapping):
            raise ValueError("speech_gesture_parameter_plan_invalid")
        axis_id = _get(parameter, "axis_id", "axisId")
        parameter_id = _get(parameter, "parameter_id", "parameterId")
        if not isinstance(axis_id, str) or not axis_id or not isinstance(parameter_id, str):
            raise ValueError("speech_gesture_parameter_plan_invalid")
        parameters_by_axis.setdefault(axis_id, []).append(parameter)

    result: dict[str, dict[str, Any]] = {}
    seen_axes: set[str] = set()
    for channel in selected_channels:
        axis_id = channel["semantic_axis_id"]
        if axis_id in seen_axes:
            raise ValueError(f"speech_gesture_axis_duplicate:{axis_id}")
        seen_axes.add(axis_id)
        axis_parameters = parameters_by_axis.get(axis_id)
        if not axis_parameters:
            raise ValueError(f"parameter_track_graph_speech_binding_missing:{axis_id}")
        axis = next(
            (
                item
                for item in plan_axes
                if isinstance(item, Mapping)
                and _get(item, "axis_id", "axisId") == axis_id
            ),
            None,
        )
        semantic_group = _get(axis, "semantic_group", "semanticGroup") if axis else None
        if not isinstance(semantic_group, str):
            semantic_group = "head" if channel["layer"] == "head" else "body"
        points = compile_speech_track_timing(
            phrases=phrases,
            hesitation_windows=hesitation_windows,
            semantic_axis_id=axis_id,
            semantic_group=semantic_group,
            channel_id=channel["channel"],
            layer=channel["layer"],
            follow_delay_ms=channel["follow_delay_ms"],
            preset=preset,
            duration_ms=duration_ms,
            sampling_identity=sampling_identity,
            resolve_initial_direction=lambda *, event, phrase_index: (
                resolve_semantic_gesture_direction(
                    semantic_axis_id=axis_id,
                    event_window_start_ms=event["window_start_ms"],
                    event_window_end_ms=event["window_end_ms"],
                    event_at_ms=event["at_ms"],
                    semantic_steps=resolved_steps,
                    plan_axes=plan_axes,
                    plan_parameters=plan_parameters,
                )
            ),
        )
        for parameter in axis_parameters:
            parameter_id = _get(parameter, "parameter_id", "parameterId")
            dynamics = _get(parameter, "dynamics")
            max_speech_offset = (
                _get(dynamics, "max_speech_offset", "maxSpeechOffset")
                if isinstance(dynamics, Mapping)
                else None
            )
            if not _finite_number(max_speech_offset) or max_speech_offset < 0:
                raise ValueError(
                    f"speech_gesture_parameter_dynamics_invalid:{parameter_id}"
                )
            if _get(parameter, "modulation") is not None:
                raise ValueError(f"parameter_track_graph_modulation_conflict:{parameter_id}")
            result[parameter_id] = {
                "kind": "speech_gesture_track",
                "preset": preset,
                "amplitude": max_speech_offset * channel["amplitude_ratio"],
                "direction": 1,
                "delay_ms": channel["follow_delay_ms"],
                "points": [
                    {
                        "at_ms": point["at_ms"],
                        "transition_ms": point["transition_ms"],
                        "value": point.get("value", 0),
                    }
                    for point in points
                ],
            }
    return result


def _append_split_phrase(
    target: list[dict[str, Any]],
    text: str,
    boundary: str,
    source_phrase_index: int,
) -> None:
    normalized = text.strip()
    if not normalized:
        return
    characters = list(normalized)
    if not any(_is_effective_speech_character(character) for character in characters):
        _append_phrase(target, normalized, boundary, source_phrase_index)
        return
    chunk = ""
    effective_length = 0
    for index, character in enumerate(characters):
        chunk += character
        if _is_effective_speech_character(character):
            effective_length += 1
        if effective_length < 18 or index == len(characters) - 1:
            continue
        _append_phrase(target, chunk, "none", source_phrase_index)
        chunk = ""
        effective_length = 0
    _append_phrase(target, chunk, boundary, source_phrase_index)


def _append_phrase(
    target: list[dict[str, Any]],
    text: str,
    boundary: str,
    source_phrase_index: int,
) -> None:
    normalized = text.strip()
    if not normalized:
        return
    if not any(_is_effective_speech_character(character) for character in normalized):
        if not target:
            return
        previous = target[-1]
        merged = _create_phrase(
            previous["text"] + normalized,
            boundary,
            previous["source_phrase_index"],
        )
        previous.update(merged)
        return
    target.append(_create_phrase(normalized, boundary, source_phrase_index))


def _create_phrase(text: str, boundary: str, source_phrase_index: int) -> dict[str, Any]:
    effective_length = max(
        1,
        sum(1 for character in text if _is_effective_speech_character(character)),
    )
    pause_weight = 4 if boundary == "strong" else 2 if boundary == "soft" else 0
    emphasis = 1.05 if boundary == "strong" else 1.0
    if re.search(r"[！!]", text):
        emphasis = 1.14
    elif re.search(r"[？?]", text):
        emphasis = 1.08
    return {
        "source_phrase_index": source_phrase_index,
        "text": text,
        "boundary": boundary,
        "weight": effective_length + pause_weight,
        "emphasis": emphasis,
    }


def _resolve_phrase_boundary(character: str) -> str:
    if re.search(r"[。！？!?；;\n]", character):
        return "strong"
    if re.search(r"[，、,:：…—]", character):
        return "soft"
    return "none"


def _is_effective_speech_character(character: str) -> bool:
    return not character.isspace() and _resolve_phrase_boundary(character) == "none" and character not in ".-"


def _resolve_step_start_times(weights: Sequence[int], duration_ms: int) -> list[int]:
    total = sum(weights)
    starts = [0]
    elapsed = weights[0]
    for index in range(1, len(weights)):
        desired = _js_round((elapsed / total) * duration_ms)
        earliest = starts[index - 1] + 1
        latest = duration_ms - (len(weights) - index)
        starts.append(min(max(desired, earliest), max(earliest, latest)))
        elapsed += weights[index]
    return starts


def _step_slot(
    index: int,
    weight: int,
    start: int,
    end: int,
    duration_ms: int,
) -> dict[str, int | float]:
    return {
        "index": index,
        "duration_weight": weight,
        "start_ms": start,
        "end_ms": end,
        "start_ratio": start / duration_ms,
        "end_ratio": end / duration_ms,
    }


def _validate_step_slots(
    slots: Sequence[Mapping[str, Any]],
    duration_ms: int,
) -> None:
    previous_end = 0
    for slot in slots:
        start, end = _step_start(slot), _step_end(slot)
        if (
            not _is_int(start)
            or not _is_int(end)
            or start < previous_end
            or end <= start
            or end > duration_ms
        ):
            raise ValueError("performance_schedule_sequence_window_invalid")
        previous_end = end


def _coalesce_phrases(
    phrases: Sequence[Mapping[str, Any]],
    maximum_count: int,
) -> list[dict[str, Any]]:
    if len(phrases) <= maximum_count:
        return [
            _build_phrase_group(phrases, [int(phrase["index"])])
            for phrase in phrases
        ]
    result: list[dict[str, Any]] = []
    for index in range(maximum_count):
        start = math.floor(index * len(phrases) / maximum_count)
        end = math.floor((index + 1) * len(phrases) / maximum_count)
        indices = list(range(start, max(start + 1, end)))
        result.append(_build_phrase_group(phrases, indices))
    return result


def _build_phrase_group(
    phrases: Sequence[Mapping[str, Any]],
    indices: Sequence[int],
) -> dict[str, Any]:
    selected = [phrases[index] for index in indices]
    return {
        "phrase_indices": list(indices),
        "text": "".join(str(phrase["text"]) for phrase in selected),
        "emphasis": max(float(phrase["emphasis"]) for phrase in selected),
        "start_ratio": float(selected[0]["start_ratio"]),
        "end_ratio": float(selected[-1]["end_ratio"]),
    }


def _compile_hesitation_windows(
    phrases: Sequence[Mapping[str, Any]],
    cue_mappings: Sequence[Mapping[str, Any]],
    alignments: Sequence[Mapping[str, Any]],
    semantic_steps: Sequence[Mapping[str, Any]],
    duration_ms: int,
    intent_tags: Sequence[str],
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for index in range(max(0, len(phrases) - 1)):
        phrase = phrases[index]
        next_phrase = phrases[index + 1]
        step_index = _step_index_after_phrase(alignments, index)
        anchor = (
            _step_start(semantic_steps[step_index])
            if step_index is not None
            else _js_round(phrase["end_ratio"] * duration_ms)
        )
        shared = {
            "anchor_at_ms": anchor,
            "step_index": step_index,
            "after_phrase_index": index,
            "phrase_indices": [index],
        }
        punctuation = _hesitation_punctuation_reason(phrase["text"])
        if punctuation:
            candidates.append(
                {
                    **shared,
                    "reason": punctuation,
                    "hold_ms": 160 if punctuation == "ellipsis" else 130,
                    "priority": 100 if punctuation == "ellipsis" else 95,
                }
            )
        if _HESITATION_TRANSITION_PATTERN.search(next_phrase["text"].strip()):
            candidates.append(
                {**shared, "reason": "transition", "hold_ms": 110, "priority": 80}
            )
        elif phrase["boundary"] == next_phrase["boundary"] == "soft":
            candidates.append(
                {
                    **shared,
                    "reason": "soft_boundary",
                    "hold_ms": 100,
                    "priority": 70,
                }
            )

    tag_text = " ".join(str(tag) for tag in intent_tags).lower()
    if _HESITATION_INTENT_PATTERN.search(tag_text):
        eligible = [
            phrase
            for phrase in phrases[:-1]
            if phrase["boundary"] != "none"
        ]
        phrase = min(
            eligible,
            key=lambda item: abs(item["end_ratio"] - 0.52),
            default=None,
        )
        if phrase is not None:
            index = int(phrase["index"])
            step_index = _step_index_after_phrase(alignments, index)
            candidates.append(
                {
                    "reason": "intent_tag",
                    "anchor_at_ms": (
                        _step_start(semantic_steps[step_index])
                        if step_index is not None
                        else _js_round(phrase["end_ratio"] * duration_ms)
                    ),
                    "hold_ms": 125,
                    "priority": 60,
                    "step_index": step_index,
                    "after_phrase_index": index,
                    "phrase_indices": [index],
                }
            )
        elif len(semantic_steps) > 1:
            candidates.append(
                {
                    "reason": "intent_tag",
                    "anchor_at_ms": _step_start(semantic_steps[1]),
                    "hold_ms": 125,
                    "priority": 60,
                    "step_index": 1,
                }
            )

    for mapping in cue_mappings:
        if (
            mapping["status"] != "mapped"
            or mapping["kind"] not in {"hesitate", "breath", "sigh"}
        ):
            continue
        targets = mapping["target_phrase_indices"]
        if not targets:
            continue
        first_target, last_target = targets[0], targets[-1]
        after_phrase_index = (
            last_target
            if mapping["position"] == "after"
            else first_target - 1 if first_target > 0 else None
        )
        step_index = (
            _step_index_after_phrase(alignments, after_phrase_index)
            if after_phrase_index is not None
            else None
        )
        anchor_phrase_index = (
            last_target if mapping["position"] == "after" else first_target
        )
        phrase = phrases[anchor_phrase_index]
        anchor = (
            _step_start(semantic_steps[step_index])
            if step_index is not None
            else _js_round(
                (
                    phrase["end_ratio"]
                    if mapping["position"] == "after"
                    else phrase["start_ratio"]
                )
                * duration_ms
            )
        )
        kind = mapping["kind"]
        candidates.append(
            {
                "reason": "speech_cue",
                "anchor_at_ms": anchor,
                "hold_ms": 140 if kind == "hesitate" else 110 if kind == "sigh" else 80,
                "priority": 115 if kind == "hesitate" else 75 if kind == "sigh" else 65,
                "step_index": step_index,
                "after_phrase_index": after_phrase_index,
                "phrase_indices": (
                    [after_phrase_index] if after_phrase_index is not None else None
                ),
            }
        )

    legal = [
        candidate
        for candidate in candidates
        if candidate["anchor_at_ms"] >= 120
        and candidate["anchor_at_ms"] + candidate["hold_ms"] <= duration_ms - 140
    ]
    if not legal:
        return []
    selected = sorted(
        legal,
        key=lambda candidate: (-candidate["priority"], candidate["anchor_at_ms"]),
    )[0]
    return [
        {
            "start_ms": selected["anchor_at_ms"],
            "resume_ms": selected["anchor_at_ms"] + selected["hold_ms"],
            "hold_ms": selected["hold_ms"],
            "step_index": selected.get("step_index"),
            "after_phrase_index": selected.get("after_phrase_index"),
        }
    ]


def _step_index_after_phrase(
    alignments: Sequence[Mapping[str, Any]],
    phrase_index: int | None,
) -> int | None:
    if phrase_index is None:
        return None
    return next(
        (
            int(item["step_index"])
            for item in alignments
            if item["phrase_index"] == phrase_index + 1
            and item["primary_for_phrase"]
            and item["step_index"] > 0
        ),
        None,
    )


def _hesitation_punctuation_reason(text: str) -> str | None:
    if re.search(r"(?:…+|\.{3,})\s*$", text):
        return "ellipsis"
    if re.search(r"(?:—+|--+)\s*$", text):
        return "dash"
    return None


def _resolve_hesitation_delay(
    windows: Sequence[Mapping[str, Any]],
    phrase_indices: Sequence[int],
    base_at_ms: int,
) -> int:
    delay = 0
    for window in windows:
        after_phrase_index = window.get("after_phrase_index")
        if base_at_ms >= window["start_ms"] or (
            after_phrase_index is not None
            and any(index > after_phrase_index for index in phrase_indices)
        ):
            delay += int(window["hold_ms"])
    return delay


def _resolve_gesture_value(
    channel_id: str,
    preset: str,
    emphasis: float,
    phrase_seed: int,
    previous_direction: int,
    initial_direction: int,
) -> dict[str, float | int]:
    minimum, maximum = _PRESET_MAGNITUDE_RANGE[preset]
    magnitude_seed = hash_performance_identity(
        f"{phrase_seed}:{channel_id}:magnitude"
    )
    direction_seed = hash_performance_identity(f"{phrase_seed}:direction")
    pitch_scale = 0.78 if "pitch" in channel_id and preset != "emphatic" else 1.0
    magnitude = (
        minimum
        + (maximum - minimum) * performance_unit_interval(magnitude_seed)
    ) * emphasis * pitch_scale
    direction = (
        initial_direction
        if initial_direction
        else previous_direction
        if previous_direction
        else 1 if direction_seed % 2 == 0 else -1
    )
    if (
        preset == "emphatic"
        and "pitch" in channel_id
        and previous_direction == 0
        and initial_direction == 0
    ):
        direction = -1
    return {"direction": direction, "value": max(-1.0, min(1.0, magnitude * direction))}


def _direction_from_parameters(
    semantic_axis_id: str,
    parameters: Sequence[Any],
) -> int:
    direction = 0
    for parameter in parameters:
        if (
            not isinstance(parameter, Mapping)
            or _get(parameter, "axis_id", "axisId") != semantic_axis_id
            or not _finite_number(_get(parameter, "weight"))
            or _get(parameter, "weight") <= 0
        ):
            continue
        target = _get(parameter, "target_value", "targetValue")
        neutral = _get(parameter, "neutral_target_value", "neutralTargetValue")
        if not _finite_number(target) or not _finite_number(neutral):
            continue
        delta = target - neutral
        if abs(delta) <= 0.001:
            continue
        current = 1 if delta > 0 else -1
        if direction and direction != current:
            return 0
        direction = current
    return direction


def _resolve_lateral_family(
    preset: str,
    plan_axes: Sequence[Mapping[str, Any]],
    semantic_steps: Sequence[Mapping[str, Any]],
) -> str:
    strength = {"yaw": 0.0, "roll": 0.0}
    axes = list(plan_axes)
    for step in semantic_steps:
        step_axes = _get(step, "axes")
        if isinstance(step_axes, Sequence) and not isinstance(step_axes, (str, bytes)):
            axes.extend(axis for axis in step_axes if isinstance(axis, Mapping))
    for axis in axes:
        axis_id = _get(axis, "axis_id", "axisId")
        family = _axis_lateral_family(axis_id) if isinstance(axis_id, str) else None
        value = _get(axis, "value")
        neutral = _get(axis, "neutral_value", "neutralValue")
        if not family or not _finite_number(value) or not _finite_number(neutral):
            continue
        bounds = _get(axis, "value_range", "valueRange")
        if (
            isinstance(bounds, Sequence)
            and not isinstance(bounds, (str, bytes))
            and len(bounds) == 2
            and all(_finite_number(item) for item in bounds)
        ):
            available = max(abs(neutral - bounds[0]), abs(bounds[1] - neutral))
        else:
            available = 1.0
        if available > 0:
            strength[family] = max(
                strength[family],
                abs(value - neutral) / available,
            )
    if abs(strength["yaw"] - strength["roll"]) > 0.000001:
        return "yaw" if strength["yaw"] > strength["roll"] else "roll"
    return "yaw" if preset in {"calm_explain", "emphatic"} else "roll"


def _axis_lateral_family(axis_id: str) -> str | None:
    if axis_id in {"head_yaw", "body_yaw", "gaze_x"}:
        return "yaw"
    if axis_id in {"head_roll", "body_roll"}:
        return "roll"
    return None


def _channel_lateral_family(channel: Mapping[str, Any] | None) -> str | None:
    if channel is None:
        return None
    channel_id = channel["channel"]
    if "yaw" in channel_id:
        return "yaw"
    if "roll" in channel_id:
        return "roll"
    return None


def _is_usable_channel(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    channel = _get(value, "channel")
    axis_id = _get(value, "semantic_axis_id", "semanticAxisId")
    layer = _get(value, "layer")
    amplitude = _get(value, "amplitude_ratio", "amplitudeRatio")
    delay = _get(value, "follow_delay_ms", "followDelayMs")
    return (
        isinstance(channel, str)
        and bool(channel.strip())
        and isinstance(axis_id, str)
        and bool(axis_id.strip())
        and layer in {"head", "body"}
        and _finite_number(amplitude)
        and 0 < amplitude <= 1
        and _is_int(delay)
        and 0 <= delay <= 600
    )


def _duration_weight(step: Mapping[str, Any]) -> Any:
    return _get(step, "duration_weight", "durationWeight")


def _step_start(step: Mapping[str, Any]) -> int:
    return int(_get(step, "start_ms", "startMs"))


def _step_end(step: Mapping[str, Any]) -> int:
    return int(_get(step, "end_ms", "endMs"))


def _get(value: Any, snake: str, camel: str | None = None) -> Any:
    if not isinstance(value, Mapping):
        return None
    if snake in value:
        return value[snake]
    return value.get(camel) if camel is not None else None


def _is_int(value: Any) -> bool:
    return type(value) is int


def _finite_number(value: Any) -> bool:
    return type(value) in {int, float} and math.isfinite(value)


def _js_round(value: float) -> int:
    return math.floor(value + 0.5)


def _clamp_integer(value: int, minimum: int, maximum: int) -> int:
    return _js_round(max(minimum, min(maximum, value)))
