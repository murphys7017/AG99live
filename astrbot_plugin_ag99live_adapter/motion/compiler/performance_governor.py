"""Pure performance budgeting for compiled semantic motion mappings."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import math
from typing import Any

GOVERNOR_VERSION = "performance_governor.v1"
COMPILED_MOTION_VERSION = "engine.compiled_semantic_motion.v1"
ACTIVE_AXIS_THRESHOLD = 0.08
DEFAULT_MAX_ACTIVE_AXES = 8
DEFAULT_MAX_SEQUENCE_STEPS = 15_000
DEFAULT_REPEAT_DIRECTION_ATTENUATION = 0.95
MIN_REPEAT_DIRECTION_ATTENUATION = 0.9
_DIRECTIONS = frozenset({"negative", "positive", "neutral", "mixed"})


def govern_semantic_motion(
    motion: Mapping[str, Any],
    *,
    continuity_envelope: Mapping[str, Any] | None = None,
    budget: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return ``({"motion": ..., "diagnostics": ...}, "")`` or ``(None, reason)``.

    The input mapping uses the snake_case form of
    ``CompiledSemanticMotion``. Budget fields may be omitted to use the
    TypeScript governor defaults. Unsupported fields and malformed values fail
    explicitly instead of being interpreted heuristically.
    """
    resolved_budget, reason = _resolve_budget(budget)
    if resolved_budget is None:
        return None, reason

    if not isinstance(motion, Mapping):
        return None, "performance_governor_motion_not_mapping"
    if motion.get("schema_version") != COMPILED_MOTION_VERSION:
        return None, "performance_governor_motion_schema_version_invalid"
    kind = motion.get("kind")
    if not isinstance(kind, str) or kind not in {"pose", "sequence"}:
        return None, "performance_governor_motion_kind_invalid"

    motion_diagnostics = motion.get("diagnostics")
    if not isinstance(motion_diagnostics, Mapping):
        return None, "performance_governor_motion_diagnostics_invalid"
    existing_warnings = motion_diagnostics.get("warnings", [])
    if not isinstance(existing_warnings, list) or any(
        not isinstance(warning, str) for warning in existing_warnings
    ):
        return None, "performance_governor_motion_warnings_invalid"

    previous_directions, reason = _read_previous_directions(continuity_envelope)
    if previous_directions is None:
        return None, reason

    truncated_axis_ids: list[str] = []
    repeated_direction_axis_ids: list[str] = []
    warnings: list[str] = []
    repeat_counts: dict[str, int] = {}

    governed_motion = deepcopy(dict(motion))
    if kind == "pose":
        axes = motion.get("axes")
        parsed_axes, reason = _validate_axes(axes, "motion")
        if parsed_axes is None:
            return None, reason
        governed_motion["axes"] = _govern_axes(
            parsed_axes,
            previous_directions,
            repeat_counts,
            resolved_budget,
            truncated_axis_ids,
            repeated_direction_axis_ids,
        )
        truncated_step_count = 0
    else:
        steps = motion.get("steps")
        if not isinstance(steps, list):
            return None, "performance_governor_motion_steps_invalid"

        parsed_steps: list[tuple[Mapping[str, Any], list[Mapping[str, Any]]]] = []
        for index, step in enumerate(steps):
            if not isinstance(step, Mapping):
                return None, f"performance_governor_step_invalid:{index}"
            parsed_axes, reason = _validate_axes(step.get("axes"), f"step:{index}")
            if parsed_axes is None:
                return None, reason
            if "window" in step:
                window = step["window"]
                if not isinstance(window, Mapping):
                    return None, f"performance_governor_step_window_invalid:{index}"
                for field in ("start_ms", "duration_ms"):
                    if not _is_finite_number(window.get(field)):
                        return None, (
                            f"performance_governor_step_window_invalid:{index}:{field}"
                        )
            parsed_steps.append((step, parsed_axes))

        timed_sequence = bool(steps and "window" in steps[0])
        source_steps = (
            parsed_steps
            if timed_sequence
            else parsed_steps[: resolved_budget["max_sequence_steps"]]
        )
        truncated_step_count = len(parsed_steps) - len(source_steps)
        if truncated_step_count > 0:
            _append_warning(
                warnings,
                f"performance_budget_steps_truncated:{truncated_step_count}",
            )

        governed_steps: list[dict[str, Any]] = []
        for index, (step, axes) in enumerate(source_steps):
            governed_step = deepcopy(dict(step))
            if index == 0:
                governed_step["axes"] = _govern_axes(
                    axes,
                    previous_directions,
                    repeat_counts,
                    resolved_budget,
                    truncated_axis_ids,
                    repeated_direction_axis_ids,
                )
            else:
                governed_step["axes"] = _select_budgeted_axes(
                    axes,
                    resolved_budget["max_active_axes"],
                    truncated_axis_ids,
                )
            governed_steps.append(governed_step)
        governed_motion["steps"] = governed_steps

    if truncated_axis_ids:
        _append_warning(
            warnings,
            "performance_budget_axes_truncated:"
            f"{len(set(truncated_axis_ids))}",
        )
    if repeated_direction_axis_ids:
        _append_warning(
            warnings,
            "performance_repeat_direction_suppressed:"
            f"{len(set(repeated_direction_axis_ids))}",
        )

    diagnostics = {
        "version": GOVERNOR_VERSION,
        "budget": dict(resolved_budget),
        "truncated_axis_ids": sorted(set(truncated_axis_ids)),
        "truncated_step_count": (
            truncated_step_count
            if kind == "sequence" and not (steps and "window" in steps[0])
            else 0
        ),
        "repeated_direction_axis_ids": sorted(set(repeated_direction_axis_ids)),
        "warnings": warnings,
    }
    if warnings:
        governed_diagnostics = dict(governed_motion["diagnostics"])
        governed_diagnostics["warnings"] = [
            *existing_warnings,
            *warnings,
        ]
        governed_motion["diagnostics"] = governed_diagnostics

    return {
        "motion": governed_motion,
        "diagnostics": diagnostics,
    }, ""


def _resolve_budget(
    budget: Mapping[str, Any] | None,
) -> tuple[dict[str, int | float] | None, str]:
    if budget is None:
        budget = {}
    if not isinstance(budget, Mapping):
        return None, "performance_governor_budget_not_mapping"

    allowed_fields = {
        "max_active_axes",
        "max_sequence_steps",
        "repeat_direction_attenuation",
    }
    for field in budget:
        if not isinstance(field, str):
            return None, "performance_governor_budget_field_name_invalid"
        if field not in allowed_fields:
            return None, f"performance_governor_budget_field_unsupported:{field}"

    resolved: dict[str, int | float] = {}
    for field, default in (
        ("max_active_axes", DEFAULT_MAX_ACTIVE_AXES),
        ("max_sequence_steps", DEFAULT_MAX_SEQUENCE_STEPS),
    ):
        raw_value = budget.get(field, default)
        if not _is_finite_number(raw_value):
            return None, f"performance_governor_budget_value_invalid:{field}"
        resolved[field] = max(1, math.floor(raw_value))

    attenuation = budget.get(
        "repeat_direction_attenuation",
        DEFAULT_REPEAT_DIRECTION_ATTENUATION,
    )
    if not _is_finite_number(attenuation):
        return None, (
            "performance_governor_budget_value_invalid:"
            "repeat_direction_attenuation"
        )
    resolved["repeat_direction_attenuation"] = max(
        MIN_REPEAT_DIRECTION_ATTENUATION,
        min(1.0, attenuation),
    )
    return resolved, ""


def _read_previous_directions(
    envelope: Mapping[str, Any] | None,
) -> tuple[dict[str, str] | None, str]:
    if envelope is None:
        return {}, ""
    if not isinstance(envelope, Mapping):
        return None, "performance_governor_continuity_context_not_mapping"
    last_plan_axes = envelope.get("last_plan_axes")
    if not isinstance(last_plan_axes, Mapping):
        return None, "performance_governor_continuity_axes_invalid"

    directions: dict[str, str] = {}
    for axis_id, direction in last_plan_axes.items():
        if not isinstance(axis_id, str):
            return None, "performance_governor_continuity_axis_id_invalid"
        if not isinstance(direction, str) or direction not in _DIRECTIONS:
            return None, (
                f"performance_governor_continuity_axis_direction_invalid:{axis_id}"
            )
        directions[axis_id] = direction
    return directions, ""


def _validate_axes(
    raw_axes: Any,
    path: str,
) -> tuple[list[Mapping[str, Any]] | None, str]:
    if not isinstance(raw_axes, list):
        return None, f"performance_governor_axes_invalid:{path}"
    axes: list[Mapping[str, Any]] = []
    for index, axis in enumerate(raw_axes):
        axis_path = f"{path}:{index}"
        if not isinstance(axis, Mapping):
            return None, f"performance_governor_axis_invalid:{axis_path}"
        if not isinstance(axis.get("axis_id"), str):
            return None, f"performance_governor_axis_id_invalid:{axis_path}"
        if not _is_finite_number(axis.get("value")):
            return None, f"performance_governor_axis_value_invalid:{axis_path}"
        if not _is_finite_number(axis.get("neutral_value")):
            return None, f"performance_governor_axis_neutral_value_invalid:{axis_path}"
        if "minimum_expression_travel" in axis:
            minimum_travel = axis["minimum_expression_travel"]
            if not _is_finite_number(minimum_travel) or minimum_travel < 0:
                return None, (
                    "performance_governor_axis_minimum_expression_travel_invalid:"
                    f"{axis_path}"
                )
        axes.append(axis)
    return axes, ""


def _govern_axes(
    axes: list[Mapping[str, Any]],
    previous_directions: Mapping[str, str],
    repeat_counts: dict[str, int],
    budget: Mapping[str, int | float],
    truncated_axis_ids: list[str],
    repeated_direction_axis_ids: list[str],
) -> list[dict[str, Any]]:
    selected = _select_budgeted_axes(
        axes,
        int(budget["max_active_axes"]),
        truncated_axis_ids,
    )
    governed: list[dict[str, Any]] = []
    for axis in selected:
        axis_id = axis["axis_id"]
        direction = _resolve_direction(axis["value"], axis["neutral_value"])
        previous_direction = previous_directions.get(axis_id)
        if (
            direction == "neutral"
            or previous_direction != direction
            or previous_direction == "mixed"
        ):
            repeat_counts[axis_id] = 0 if direction == "neutral" else 1
            governed.append(dict(axis))
            continue

        repeat_count = repeat_counts.get(axis_id, 1) + 1
        repeat_counts[axis_id] = repeat_count
        attenuation = max(
            MIN_REPEAT_DIRECTION_ATTENUATION,
            float(budget["repeat_direction_attenuation"])
            ** min(repeat_count - 1, 3),
        )
        attenuated_axis = _attenuate_axis(axis, attenuation)
        if abs(attenuated_axis["value"] - axis["value"]) > 0.0001:
            repeated_direction_axis_ids.append(axis_id)
        governed.append(attenuated_axis)
    return governed


def _select_budgeted_axes(
    axes: list[Mapping[str, Any]],
    max_active_axes: int,
    truncated_axis_ids: list[str],
) -> list[dict[str, Any]]:
    active = [
        axis
        for axis in axes
        if _axis_strength(axis) >= ACTIVE_AXIS_THRESHOLD
    ]
    if len(active) <= max_active_axes:
        return [dict(axis) for axis in axes]

    retained = {
        axis["axis_id"]
        for axis in sorted(
            active,
            key=lambda axis: (
                -int("minimum_expression_travel" in axis),
                -_axis_strength(axis),
                axis["axis_id"],
            ),
        )[:max_active_axes]
    }
    truncated_axis_ids.extend(
        axis["axis_id"] for axis in active if axis["axis_id"] not in retained
    )
    return [dict(axis) for axis in axes if axis["axis_id"] in retained]


def _resolve_direction(value: float, neutral_value: float) -> str:
    delta = value - neutral_value
    if delta > ACTIVE_AXIS_THRESHOLD:
        return "positive"
    if delta < -ACTIVE_AXIS_THRESHOLD:
        return "negative"
    return "neutral"


def _axis_strength(axis: Mapping[str, Any]) -> float:
    return abs(axis["value"] - axis["neutral_value"])


def _attenuate_axis(
    axis: Mapping[str, Any],
    attenuation: float,
) -> dict[str, Any]:
    delta = axis["value"] - axis["neutral_value"]
    minimum_travel = axis.get("minimum_expression_travel", 0)
    distance = max(abs(delta) * attenuation, minimum_travel)
    value = axis["neutral_value"] + math.copysign(distance, delta)
    if not math.isfinite(value):
        value = axis["value"]
    result = dict(axis)
    result["value"] = value
    return result


def _append_warning(warnings: list[str], warning: str) -> None:
    if warning not in warnings:
        warnings.append(warning)


def _is_finite_number(value: Any) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False
