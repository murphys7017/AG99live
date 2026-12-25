"""Validate and normalize the current timed-ms training protocol."""

from __future__ import annotations

import json
import math
from typing import Any, Mapping


TRAINING_PROTOCOL = "ag99live.timed_ms.v1"
MAX_MOTION_STEPS = 8
MAX_DURATION_MS = 15_000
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
    return {
        "id": axis_id,
        "value_range": (low, high),
        "neutral": neutral,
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


def _validate_timed_points(
    points: Any,
    *,
    specs: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_MOTION_STEPS:
        raise ValueError("timed_array_length")
    normalized: list[dict[str, Any]] = []
    total_ms = 0
    for point in points:
        if not isinstance(point, Mapping) or "ms" not in point:
            raise ValueError("timed_step_shape")
        ms = point.get("ms")
        if type(ms) is not int or ms <= 0:
            raise ValueError("timed_step_ms")
        raw_values = point.get("axis_values")
        if raw_values is None:
            raw_values = {key: value for key, value in point.items() if key != "ms"}
        values = _normalize_axis_values(raw_values, specs)
        if values is None:
            raise ValueError("timed_step_axis_values")
        normalized.append({"ms": ms, **values})
        total_ms += ms
    if total_ms > MAX_DURATION_MS:
        raise ValueError("timed_duration")
    if not any(len(point) > 1 for point in normalized):
        raise ValueError("timed_expression_axes_missing")
    return normalized


def _flatten_motion_steps(
    raw_steps: Any,
    specs: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if not isinstance(raw_steps, list):
        raise ValueError("motion_steps_required")
    points: list[dict[str, Any]] = []
    for step in raw_steps:
        if not isinstance(step, Mapping) or set(step) != {"axis_values", "ms"}:
            raise ValueError("motion_step_shape")
        points.append({"ms": step["ms"], "axis_values": step["axis_values"]})
    return _validate_timed_points(points, specs=specs)


def convert_motion_target(
    target: Any,
    *,
    system_prompt: str = "",
    axes: Any = None,
) -> tuple[list[dict[str, Any]], str, str]:
    """Accept only current timed-ms targets; reject historical shapes."""
    specs = _axis_specs(system_prompt=system_prompt, axes=axes)
    if isinstance(target, list):
        return (
            _validate_timed_points(target, specs=specs),
            "timed_ms_array",
            "direct",
        )
    if isinstance(target, Mapping) and "motion_steps" in target:
        return (
            _flatten_motion_steps(target["motion_steps"], specs),
            "motion_steps",
            "motion_steps_to_timed_ms",
        )
    raise ValueError("current_timed_ms_target_required")


def rewrite_system_prompt(system_prompt: str) -> str:
    """Keep the recorded capability while applying current instructions."""

    capability = _capability_from_system(system_prompt)
    if capability is None:
        return TIMED_SYSTEM_PROMPT
    if CAPABILITY_MARKER in system_prompt:
        return TIMED_SYSTEM_PROMPT + "\n\n" + CAPABILITY_MARKER + compact(capability)
    return TIMED_SYSTEM_PROMPT + AXES_MARKER + compact(capability.get("axes", []))


def normalize_training_record(
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], str, str]:
    """Validate one chat record and rewrite its instruction to the current protocol."""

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
