"""Normalize historical motion targets into the current timed-ms protocol."""

from __future__ import annotations

import json
import math
from typing import Any, Mapping


TRAINING_PROTOCOL = "ag99live.timed_ms.v1"
MAX_MOTION_STEPS = 8
MAX_DURATION_MS = 15_000
MIN_WEIGHTED_DURATION_MS = 1
LEGACY_LEVEL_FRACTIONS = {0: 0.0, 1: 0.30, 2: 0.50, 3: 0.70, 4: 1.0}
AXES_MARKER = "\n可用轴："
CAPABILITY_MARKER = "Live2D 能力："

TIMED_SYSTEM_PROMPT = (
    "为桌宠设计跟随当前台词的连续表情，优先表达面部情绪。"
    "只输出1至8步的JSON数组。每步ms表示到达目标姿态的正整数毫秒，"
    "总计至多15000毫秒。轴名和ms并列，仅写变化的轴，省略的轴保持，"
    "只有ms表示停留。每个有表情变化的点要同时考虑相互配合的面部轴，"
    "笑意通常同时使用眼睛、嘴角和眉形，惊讶通常同时使用睁眼、眉形和视线，"
    "疑惑、悲伤、愤怒和眨眼也要使用对应的多轴组合。头部和身体只作为面部表情的辅助，"
    "除非台词明确要求姿态变化，不要用身体动作替代表情。按短语和重音安排变化，"
    "保留停留点和回到自然状态的收束点。达到最后一步后立即结束并闭合数组，"
    "不要重复已有步骤，不要输出第9步。"
)


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _axis_spec(axis: Any) -> dict[str, Any] | None:
    if not isinstance(axis, Mapping):
        return None
    axis_id = str(axis.get("id") or "").strip()
    if not axis_id:
        return None
    raw_range = axis.get("value_range")
    if (
        isinstance(raw_range, (list, tuple))
        and len(raw_range) == 2
        and _finite_number(raw_range[0]) is not None
        and _finite_number(raw_range[1]) is not None
        and float(raw_range[0]) < float(raw_range[1])
    ):
        low, high = float(raw_range[0]), float(raw_range[1])
    else:
        low, high = 0.0, 100.0
    neutral = _finite_number(axis.get("neutral"))
    neutral = (low + high) / 2.0 if neutral is None else min(high, max(low, neutral))
    anchors: dict[int, float] = {}
    raw_anchors = axis.get("level_anchors")
    if isinstance(raw_anchors, Mapping):
        for raw_level, raw_value in raw_anchors.items():
            try:
                level = int(raw_level)
            except (TypeError, ValueError):
                continue
            number = _finite_number(raw_value)
            if number is not None and -4 <= level <= 4:
                anchors[level] = min(high, max(low, number))
    return {
        "id": axis_id,
        "value_range": (low, high),
        "neutral": neutral,
        "level_anchors": anchors,
    }


def _capability_from_system(system_prompt: str) -> Mapping[str, Any] | None:
    if not isinstance(system_prompt, str):
        return None
    marker = CAPABILITY_MARKER if CAPABILITY_MARKER in system_prompt else AXES_MARKER
    if marker not in system_prompt:
        return None
    suffix = system_prompt.split(marker, 1)[1].lstrip()
    try:
        value, _ = json.JSONDecoder().raw_decode(suffix)
    except json.JSONDecodeError:
        return None
    if marker == AXES_MARKER and isinstance(value, list):
        return {"axes": value}
    return value if isinstance(value, Mapping) else None


def _axis_specs(
    *,
    system_prompt: str,
    axes: Any = None,
) -> dict[str, dict[str, Any]]:
    raw_axes = axes
    if not isinstance(raw_axes, list) or not raw_axes:
        capability = _capability_from_system(system_prompt)
        raw_axes = capability.get("axes") if isinstance(capability, Mapping) else []
    specs = {}
    for axis in raw_axes or []:
        spec = _axis_spec(axis)
        if spec is not None:
            specs[spec["id"]] = spec
    return specs


def training_axes_from_context(
    system_prompt: str,
    axes: Any = None,
    *,
    observed_axis_ids: Any = (),
) -> tuple[list[dict[str, Any]], str]:
    """Resolve a serializable axis list for a normalized training prompt."""

    raw_axes = axes
    source = "request_training_axes"
    if not isinstance(raw_axes, list) or not raw_axes:
        capability = _capability_from_system(system_prompt)
        raw_axes = capability.get("axes") if isinstance(capability, Mapping) else []
        source = "system_prompt" if raw_axes else "observed_default_range"

    normalized: list[dict[str, Any]] = []
    for raw_axis in raw_axes or []:
        spec = _axis_spec(raw_axis)
        if spec is None:
            continue
        item = dict(raw_axis)
        item["id"] = spec["id"]
        item["value_range"] = list(spec["value_range"])
        item["neutral"] = spec["neutral"]
        if spec["level_anchors"]:
            item["level_anchors"] = {
                str(level): value
                for level, value in spec["level_anchors"].items()
            }
        normalized.append(item)
    if normalized:
        return normalized, source

    axis_ids = sorted(
        {
            str(axis_id).strip()
            for axis_id in observed_axis_ids
            if isinstance(axis_id, str) and axis_id.strip()
        }
    )
    return [
        {"id": axis_id, "value_range": [0.0, 100.0], "neutral": 50.0}
        for axis_id in axis_ids
    ], "observed_default_range"


def _normalize_axis_values(
    raw_values: Any,
    specs: dict[str, dict[str, Any]],
) -> dict[str, float] | None:
    if not isinstance(raw_values, Mapping) or not raw_values:
        return None
    values: dict[str, float] = {}
    for raw_axis_id, raw_value in raw_values.items():
        axis_id = str(raw_axis_id or "").strip()
        number = _finite_number(raw_value)
        if not axis_id or number is None:
            return None
        spec = specs.get(axis_id)
        if spec is None:
            if specs:
                return None
            if not 0.0 <= number <= 100.0:
                return None
            values[axis_id] = round(number, 3)
            continue
        low, high = spec["value_range"]
        if number < low or number > high:
            return None
        values[axis_id] = round(number, 3)
    return values


def _legacy_level_value(level: int, spec: dict[str, Any]) -> float:
    anchors = spec.get("level_anchors") or {}
    if level in anchors:
        return round(float(anchors[level]), 3)
    low, high = spec["value_range"]
    neutral = float(spec["neutral"])
    if level == 0:
        return round(neutral, 3)
    fraction = LEGACY_LEVEL_FRACTIONS[abs(level)]
    span = high - neutral if level > 0 else neutral - low
    return round(neutral + (span if level > 0 else -span) * fraction, 3)


def _convert_axis_levels(
    raw_levels: Any,
    specs: dict[str, dict[str, Any]],
) -> dict[str, float] | None:
    if not isinstance(raw_levels, Mapping) or not raw_levels or not specs:
        return None
    values: dict[str, float] = {}
    for raw_axis_id, raw_level in raw_levels.items():
        axis_id = str(raw_axis_id or "").strip()
        if not axis_id or type(raw_level) is not int or not -4 <= raw_level <= 4:
            return None
        spec = specs.get(axis_id)
        if spec is None:
            return None
        values[axis_id] = _legacy_level_value(raw_level, spec)
    return values


def _weighted_durations(weights: list[float], total_ms: int) -> list[int] | None:
    if (
        not weights
        or total_ms < len(weights)
        or any(not math.isfinite(weight) or weight <= 0 for weight in weights)
    ):
        return None

    max_weight = max(weights)
    scaled_weights = [weight / max_weight for weight in weights]
    weight_sum = math.fsum(scaled_weights)
    distributable_ms = total_ms - len(weights)
    shares = [
        distributable_ms * weight / weight_sum for weight in scaled_weights
    ]
    whole_ms = [math.floor(share) for share in shares]
    durations = [1 + value for value in whole_ms]
    remainder = distributable_ms - sum(whole_ms)
    order = sorted(
        range(len(weights)),
        key=lambda index: (-(shares[index] - whole_ms[index]), index),
    )
    for index in order[:remainder]:
        durations[index] += 1
    return durations if sum(durations) == total_ms else None


def _normalize_step(
    raw_step: Mapping[str, Any],
    specs: dict[str, dict[str, Any]],
) -> tuple[dict[str, float] | None, str]:
    if "axis_values" in raw_step and "axis_levels" in raw_step:
        return None, "conflicting_axis_shapes"
    if "axis_values" in raw_step:
        if raw_step["axis_values"] == {}:
            return {}, "axis_values"
        values = _normalize_axis_values(raw_step["axis_values"], specs)
        return values, "axis_values"
    if "axis_levels" in raw_step:
        values = _convert_axis_levels(raw_step["axis_levels"], specs)
        return values, "axis_levels"
    values = {
        key: value
        for key, value in raw_step.items()
        if key not in {"ms", "duration_weight"}
    }
    if not values:
        return {}, "flat_axes"
    return _normalize_axis_values(values, specs), "flat_axes"


def _validate_timed_points(points: Any) -> list[dict[str, Any]]:
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_MOTION_STEPS:
        raise ValueError("timed_array_length")
    normalized: list[dict[str, Any]] = []
    total_ms = 0
    for point in points:
        if not isinstance(point, Mapping) or type(point.get("ms")) is not int:
            raise ValueError("timed_step_ms")
        if point["ms"] <= 0:
            raise ValueError("timed_step_ms")
        values = {
            key: value for key, value in point.items() if key != "ms"
        }
        normalized.append({"ms": point["ms"], **values})
        total_ms += point["ms"]
    if total_ms > MAX_DURATION_MS:
        raise ValueError("timed_duration")
    return normalized


def convert_motion_target(
    target: Any,
    *,
    system_prompt: str = "",
    axes: Any = None,
) -> tuple[list[dict[str, Any]], str, str]:
    """Convert a raw target into timed points.

    Returns ``(points, source_shape, conversion_status)``. The returned points
    are always the current flat timed-ms form.
    """

    specs = _axis_specs(system_prompt=system_prompt, axes=axes)
    if isinstance(target, list):
        points: list[dict[str, Any]] = []
        used_legacy = False
        for raw_point in target:
            if not isinstance(raw_point, Mapping) or type(raw_point.get("ms")) is not int:
                raise ValueError("timed_step_ms")
            values, shape = _normalize_step(raw_point, specs)
            if values is None:
                raise ValueError("axis_mapping")
            used_legacy = used_legacy or shape != "flat_axes"
            points.append({"ms": raw_point["ms"], **values})
        return (
            _validate_timed_points(points),
            "timed_ms_array" if not used_legacy else "timed_steps_with_nested_axes",
            "direct" if not used_legacy else "nested_axes_to_timed_ms",
        )

    if not isinstance(target, Mapping):
        raise ValueError("motion_target_object")
    if "motion_resource_id" in target:
        raise ValueError("motion_resource_only")

    duration = target.get("duration_hint_ms")
    if type(duration) is not int or not MIN_WEIGHTED_DURATION_MS <= duration <= MAX_DURATION_MS:
        duration = None

    raw_steps = target.get("motion_steps")
    if isinstance(raw_steps, list):
        if not 1 <= len(raw_steps) <= MAX_MOTION_STEPS:
            raise ValueError("motion_steps_length")
        steps: list[tuple[dict[str, float], int | None, str]] = []
        for raw_step in raw_steps:
            if not isinstance(raw_step, Mapping):
                raise ValueError("motion_step_shape")
            values, shape = _normalize_step(raw_step, specs)
            if values is None:
                raise ValueError("axis_mapping")
            raw_ms = raw_step.get("ms")
            raw_weight = raw_step.get("duration_weight")
            if raw_ms is not None and (type(raw_ms) is not int or raw_ms <= 0):
                raise ValueError("motion_step_ms")
            if raw_weight is not None:
                weight = _finite_number(raw_weight)
                if weight is None or weight <= 0:
                    raise ValueError("duration_weight")
            steps.append((values, raw_ms, shape))

        explicit_ms = [ms for _values, ms, _shape in steps]
        if all(ms is not None for ms in explicit_ms):
            points = [
                {"ms": int(ms), **values}
                for values, ms, _shape in steps
            ]
            return (
                _validate_timed_points(points),
                "timed_motion_steps",
                "nested_motion_steps_to_timed_ms",
            )
        if any(ms is not None for ms in explicit_ms):
            if duration is None:
                raise ValueError("duration_hint_ms_required_for_mixed_conversion")
            fixed_ms = sum(ms or 0 for ms in explicit_ms)
            weighted_indexes = [
                index for index, ms in enumerate(explicit_ms) if ms is None
            ]
            weighted_durations = _weighted_durations(
                [
                    _finite_number(raw_steps[index].get("duration_weight", 1))
                    or 1.0
                    for index in weighted_indexes
                ],
                duration - fixed_ms,
            )
            if weighted_durations is None:
                raise ValueError("mixed_duration_allocation")
            durations = [int(ms or 0) for ms in explicit_ms]
            for index, step_ms in zip(weighted_indexes, weighted_durations):
                durations[index] = step_ms
            source_shape = "mixed_motion_steps"
            status = "mixed_steps_to_timed_ms"
        else:
            if duration is None:
                raise ValueError("duration_hint_ms_required_for_weighted_conversion")
            weights = [
                _finite_number(raw_step.get("duration_weight", 1)) or 1.0
                for raw_step in raw_steps
            ]
            durations = _weighted_durations(weights, duration)
            if durations is None:
                raise ValueError("weighted_duration_allocation")
            source_shape = (
                "weighted_motion_steps"
                if all(shape == "axis_values" for _values, _ms, shape in steps)
                else "legacy_motion_steps"
            )
            status = (
                "weighted_to_timed_ms"
                if source_shape == "weighted_motion_steps"
                else "legacy_steps_to_timed_ms"
            )
        points = [
            {"ms": step_ms, **values}
            for step_ms, (values, _raw_ms, _shape) in zip(durations, steps)
        ]
        return _validate_timed_points(points), source_shape, status

    if "axis_values" in target:
        values = _normalize_axis_values(target["axis_values"], specs)
        source_shape = "axis_values_root"
        status = "axis_values_to_timed_ms"
    elif "axis_levels" in target:
        values = _convert_axis_levels(target["axis_levels"], specs)
        source_shape = "axis_levels_root"
        status = "axis_levels_to_timed_ms"
    else:
        raise ValueError("unsupported_motion_shape")
    if values is None or duration is None:
        raise ValueError("root_target_conversion")
    return _validate_timed_points([{"ms": duration, **values}]), source_shape, status


def rewrite_system_prompt(system_prompt: str) -> str:
    """Keep the recorded capability while replacing historical instructions."""

    capability = _capability_from_system(system_prompt)
    if capability is None:
        return TIMED_SYSTEM_PROMPT
    if CAPABILITY_MARKER in system_prompt:
        return TIMED_SYSTEM_PROMPT + "\n\n" + CAPABILITY_MARKER + compact(capability)
    return TIMED_SYSTEM_PROMPT + AXES_MARKER + compact(capability.get("axes", []))


def normalize_training_record(
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], str, str]:
    """Convert one chat record and rewrite its instruction to the current protocol."""

    messages = record.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages_missing")
    assistant_index = len(messages) - 1
    assistant = messages[assistant_index]
    if not isinstance(assistant, Mapping) or assistant.get("role") != "assistant":
        raise ValueError("assistant_message_missing")
    try:
        target = json.loads(str(assistant.get("content") or ""))
    except json.JSONDecodeError as exc:
        raise ValueError("assistant_target_json") from exc
    system_prompt = next(
        (
            str(message.get("content") or "")
            for message in messages
            if isinstance(message, Mapping) and message.get("role") == "system"
        ),
        "",
    )
    points, source_shape, conversion_status = convert_motion_target(
        target,
        system_prompt=system_prompt,
    )
    normalized_messages = [dict(message) for message in messages]
    for message in normalized_messages:
        if message.get("role") == "system":
            message["content"] = rewrite_system_prompt(str(message.get("content") or ""))
            break
    normalized_messages[assistant_index]["content"] = compact(points)
    normalized = dict(record)
    normalized["messages"] = normalized_messages
    return normalized, source_shape, conversion_status


__all__ = [
    "TRAINING_PROTOCOL",
    "TIMED_SYSTEM_PROMPT",
    "compact",
    "convert_motion_target",
    "normalize_training_record",
    "training_axes_from_context",
]
