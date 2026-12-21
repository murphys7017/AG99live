"""Compile timed and weighted motion steps into validator-shaped tracks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import math
from typing import Any

MIN_DURATION_MS = 320
MAX_DURATION_MS = 15_000
MAX_KEYFRAME_COUNT = MAX_DURATION_MS + 1
MIN_SEQUENCE_HOLD_MS = 120
NEUTRAL_TRAVEL_EPSILON = 0.01
MIN_NON_NEUTRAL_RELEASE_MS = 360
MAX_SEQUENCE_RELEASE_MS = 1000

_CURVE_PRESETS = frozenset(
    {
        "smooth_hold",
        "snap_hold_soft_release",
        "slow_build_quick_release",
        "pulse_settle",
        "breathing_swell",
    }
)
_PLAN_SOURCES = frozenset(
    {
        "semantic_axis",
        "relation_graph",
        "speech_pose",
        "expression",
        "continuity",
        "manual",
    }
)


def compile_sequence_tracks(
    *,
    step_plans: Sequence[Mapping[str, Any]],
    motion_steps: Sequence[Mapping[str, Any]],
    base_timing: Mapping[str, Any],
    profile: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """Return composed timing and parameters for normalized motion steps.

    The input step plans are expected to have passed the single-pose plan
    validator. The returned object contains only the ``timing`` and
    ``parameters`` fields to merge into the enclosing plan.
    """
    if (
        not isinstance(step_plans, Sequence)
        or isinstance(step_plans, (str, bytes))
        or not step_plans
        or not isinstance(motion_steps, Sequence)
        or isinstance(motion_steps, (str, bytes))
        or len(step_plans) != len(motion_steps)
        or not isinstance(motion_steps[0], Mapping)
    ):
        return None, "sequence_tracks_step_count_invalid"

    timing, reason = _normalize_timing(base_timing)
    if timing is None:
        return None, reason
    axes, bindings, reason = _profile_indexes(profile)
    if reason:
        return None, reason

    parameter_steps: list[list[Mapping[str, Any]]] = []
    for index, plan in enumerate(step_plans):
        parameters, reason = _validated_parameters(plan, axes, bindings)
        if parameters is None:
            return None, f"sequence_tracks_step_invalid:{index}:{reason}"
        parameter_steps.append(parameters)

    timed = "ms" in motion_steps[0]
    durations_or_weights: list[int] = []
    if timed:
        authored_duration_ms = 0
        for index, step in enumerate(motion_steps):
            if (
                not isinstance(step, Mapping)
                or set(step) != {"axis_values", "ms"}
                or not isinstance(step.get("axis_values"), Mapping)
                or type(step.get("ms")) is not int
                or step["ms"] < 1
            ):
                return None, f"sequence_tracks_timed_step_invalid:{index}"
            durations_or_weights.append(step["ms"])
            authored_duration_ms += step["ms"]
        if authored_duration_ms > MAX_DURATION_MS:
            return None, "sequence_tracks_timed_duration_out_of_range"
        requested_release_ms, reason = _resolve_release_ms(parameter_steps, axes)
        if requested_release_ms is None:
            return None, reason
        action_duration_ms = min(
            authored_duration_ms,
            MAX_DURATION_MS - requested_release_ms,
        )
        if action_duration_ms < len(motion_steps):
            return None, "sequence_tracks_timed_windows_too_short"
        duration_ms = max(
            MIN_DURATION_MS,
            action_duration_ms + requested_release_ms,
        )
        release_ms = duration_ms - action_duration_ms
        step_durations, reason = _scale_timed_steps(
            durations_or_weights,
            action_duration_ms,
        )
        if step_durations is None:
            return None, reason
        sequence_timing = {
            "duration_ms": duration_ms,
            "blend_in_ms": 0,
            "hold_ms": action_duration_ms,
            "blend_out_ms": release_ms,
        }
    else:
        weights: list[int] = []
        for index, step in enumerate(motion_steps):
            if (
                not isinstance(step, Mapping)
                or set(step) != {"axis_values", "duration_weight"}
                or not isinstance(step.get("axis_values"), Mapping)
                or not step["axis_values"]
                or type(step.get("duration_weight")) is not int
                or not 1 <= step["duration_weight"] <= 3
            ):
                return None, f"sequence_tracks_weighted_step_invalid:{index}"
            weights.append(step["duration_weight"])
        requested_release_ms, reason = _resolve_release_ms(parameter_steps, axes)
        if requested_release_ms is None:
            return None, reason
        release_ms = min(
            requested_release_ms,
            max(
                0,
                timing["duration_ms"]
                - timing["blend_in_ms"]
                - MIN_SEQUENCE_HOLD_MS,
            ),
        )
        action_duration_ms = timing["duration_ms"] - release_ms
        if action_duration_ms < len(motion_steps):
            return None, "sequence_tracks_weighted_windows_too_short"
        step_durations = _allocate_weighted_steps(weights, action_duration_ms)
        sequence_timing = {
            **timing,
            "hold_ms": timing["duration_ms"] - timing["blend_in_ms"] - release_ms,
            "blend_out_ms": release_ms,
        }

    starts: list[int] = []
    cursor = 0
    for step_duration in step_durations:
        starts.append(cursor)
        cursor += step_duration
    if cursor != action_duration_ms:
        return None, "sequence_tracks_duration_partition_invalid"

    tracks = (
        _compile_timed_tracks(parameter_steps, starts, step_durations, axes)
        if timed
        else _compile_weighted_tracks(parameter_steps, starts, step_durations, axes)
    )
    if tracks is None:
        return None, "sequence_tracks_parameters_empty"
    for parameter in tracks:
        reason = _validate_output_keyframes(
            parameter.get("keyframes"),
            activation_at_ms=parameter["activation_at_ms"],
            duration_ms=sequence_timing["duration_ms"],
            axis_range=axes[parameter["axis_id"]]["value_range"],
            output_range=bindings[parameter["parameter_id"]]["output_range"],
        )
        if reason:
            return None, f"sequence_tracks_output_invalid:{parameter['parameter_id']}:{reason}"

    step_windows = [
        {
            "index": index,
            "start_ms": start_ms,
            "end_ms": start_ms + step_duration_ms,
            "duration_weight": (
                motion_steps[index].get("duration_weight", 1)
                if not timed
                else 1
            ),
        }
        for index, (start_ms, step_duration_ms) in enumerate(
            zip(starts, step_durations)
        )
    ]
    return {
        "timing": sequence_timing,
        "parameters": tracks,
        "step_windows": step_windows,
    }, ""


def _normalize_timing(
    value: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(value, Mapping):
        return None, "sequence_tracks_base_timing_invalid"
    duration = value.get("duration_ms")
    blend_in = value.get("blend_in_ms")
    hold = value.get("hold_ms")
    blend_out = value.get("blend_out_ms")
    if (
        any(type(item) is not int for item in (duration, blend_in, hold, blend_out))
        or not MIN_DURATION_MS <= duration <= MAX_DURATION_MS
        or min(blend_in, hold, blend_out) < 0
        or blend_in + hold + blend_out != duration
    ):
        return None, "sequence_tracks_base_timing_invalid"
    result = {
        "duration_ms": duration,
        "blend_in_ms": blend_in,
        "hold_ms": hold,
        "blend_out_ms": blend_out,
    }
    curve_preset = value.get("curve_preset")
    if curve_preset is not None:
        if not isinstance(curve_preset, str) or curve_preset not in _CURVE_PRESETS:
            return None, "sequence_tracks_base_timing_invalid"
        result["curve_preset"] = curve_preset
    return result, ""


def _profile_indexes(
    profile: Mapping[str, Any],
) -> tuple[
    dict[str, dict[str, Any]] | None,
    dict[str, dict[str, Any]] | None,
    str,
]:
    raw_axes = profile.get("axes") if isinstance(profile, Mapping) else None
    if not isinstance(raw_axes, list):
        return None, None, "sequence_tracks_profile_invalid"
    axes: dict[str, dict[str, Any]] = {}
    bindings: dict[str, dict[str, Any]] = {}
    for raw_axis in raw_axes:
        if not isinstance(raw_axis, Mapping):
            return None, None, "sequence_tracks_profile_invalid"
        axis_id = raw_axis.get("id")
        neutral = raw_axis.get("neutral")
        value_range = _numeric_range(raw_axis.get("value_range"))
        raw_bindings = raw_axis.get("parameter_bindings")
        if (
            not _text(axis_id)
            or axis_id in axes
            or not _finite_number(neutral)
            or value_range is None
            or not value_range[0] <= neutral <= value_range[1]
            or not isinstance(raw_bindings, list)
        ):
            return None, None, "sequence_tracks_profile_invalid"
        axes[axis_id] = {"neutral": neutral, "value_range": value_range}
        for raw_binding in raw_bindings:
            if not isinstance(raw_binding, Mapping):
                return None, None, "sequence_tracks_profile_invalid"
            parameter_id = raw_binding.get("parameter_id")
            output_range = _numeric_range(raw_binding.get("output_range"))
            if (
                not _text(parameter_id)
                or parameter_id in bindings
                or output_range is None
            ):
                return None, None, "sequence_tracks_profile_invalid"
            bindings[parameter_id] = {
                "axis_id": axis_id,
                "output_range": output_range,
            }
    if not axes or not bindings:
        return None, None, "sequence_tracks_profile_invalid"
    return axes, bindings, ""


def _validated_parameters(
    plan: Mapping[str, Any],
    axes: Mapping[str, Mapping[str, Any]],
    bindings: Mapping[str, Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]] | None, str]:
    if not isinstance(plan, Mapping) or not isinstance(plan.get("parameters"), list):
        return None, "parameters_invalid"
    parameters = plan["parameters"]
    seen: set[str] = set()
    for parameter in parameters:
        if not isinstance(parameter, Mapping):
            return None, "parameter_invalid"
        axis_id = parameter.get("axis_id")
        parameter_id = parameter.get("parameter_id")
        binding = bindings.get(parameter_id) if isinstance(parameter_id, str) else None
        if (
            not _text(axis_id)
            or not _text(parameter_id)
            or parameter_id in seen
            or binding is None
            or binding["axis_id"] != axis_id
        ):
            return None, "parameter_binding_invalid"
        target = parameter.get("target_value")
        neutral_target = parameter.get("neutral_target_value")
        weight = parameter.get("weight")
        source = parameter.get("source")
        input_value = parameter.get("input_value")
        axis_range = axes[axis_id]["value_range"]
        output_range = binding["output_range"]
        if (
            not _finite_number(target)
            or not _in_range(target, output_range)
            or not _finite_number(neutral_target)
            or not _in_range(neutral_target, output_range)
            or not _finite_number(weight)
            or not 0 <= weight <= 1
            or not isinstance(source, str)
            or source not in _PLAN_SOURCES
            or (
                "input_value" in parameter
                and (
                    not _finite_number(input_value)
                    or not _in_range(input_value, axis_range)
                )
            )
        ):
            return None, "parameter_value_invalid"
        seen.add(parameter_id)
    return parameters, ""


def _resolve_release_ms(
    parameter_steps: Sequence[Sequence[Mapping[str, Any]]],
    axes: Mapping[str, Mapping[str, Any]],
) -> tuple[int | None, str]:
    last_by_id: dict[str, Mapping[str, Any]] = {}
    for parameters in parameter_steps:
        for parameter in parameters:
            last_by_id[parameter["parameter_id"]] = parameter
    if not last_by_id:
        return None, "sequence_tracks_parameters_empty"

    largest_travel = 0.0
    for parameter in last_by_id.values():
        input_value = parameter.get("input_value")
        axis = axes[parameter["axis_id"]]
        if not _finite_number(input_value):
            return None, f"sequence_tracks_input_value_missing:{parameter['parameter_id']}"
        neutral = axis["neutral"]
        value_range = axis["value_range"]
        available = max(abs(neutral - value_range[0]), abs(value_range[1] - neutral))
        if available > 0:
            largest_travel = max(
                largest_travel,
                min(1.0, abs(input_value - neutral) / available),
            )
    if largest_travel <= NEUTRAL_TRAVEL_EPSILON:
        return 120, ""
    release = MIN_NON_NEUTRAL_RELEASE_MS + (
        MAX_SEQUENCE_RELEASE_MS - MIN_NON_NEUTRAL_RELEASE_MS
    ) * math.sqrt(largest_travel)
    return math.floor(release + 0.5), ""


def _compile_timed_tracks(
    parameter_steps: Sequence[Sequence[Mapping[str, Any]]],
    starts: Sequence[int],
    durations: Sequence[int],
    axes: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    tracks: dict[str, dict[str, Any]] = {}
    explicitly_controlled: set[str] = set()
    for index, parameters in enumerate(parameter_steps):
        for parameter in parameters:
            parameter_id = parameter["parameter_id"]
            source = parameter["source"]
            if source == "speech_pose":
                if parameter_id not in tracks:
                    tracks[parameter_id] = {
                        "template": parameter,
                        "last": parameter,
                        "activation": starts[index],
                        "frames": None,
                    }
                continue
            if source == "relation_graph" and parameter["axis_id"] in explicitly_controlled:
                continue
            if source == "semantic_axis":
                explicitly_controlled.add(parameter["axis_id"])

            track = tracks.get(parameter_id)
            if track is None or track["frames"] is None:
                anchor = {
                    "at_ms": starts[index],
                    "transition_ms": 0,
                    "target_value": parameter["neutral_target_value"],
                    "input_value": axes[parameter["axis_id"]]["neutral"],
                }
                track = {
                    "template": parameter,
                    "last": parameter,
                    "activation": starts[index],
                    "frames": [anchor],
                }
                tracks[parameter_id] = track
            track["last"] = parameter
            track["frames"].append(
                _target_frame(parameter, starts[index], durations[index])
            )
    if not tracks:
        return None
    return [
        _output_parameter(track["template"], track["activation"], track["frames"])
        for track in tracks.values()
    ]


def _compile_weighted_tracks(
    parameter_steps: Sequence[Sequence[Mapping[str, Any]]],
    starts: Sequence[int],
    durations: Sequence[int],
    axes: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]] | None:
    tracks: dict[str, dict[str, Any]] = {}
    for index, parameters in enumerate(parameter_steps):
        for parameter in parameters:
            parameter_id = parameter["parameter_id"]
            track = tracks.get(parameter_id)
            if track is None:
                track = {
                    "template": parameter,
                    "last": parameter,
                    "activation": starts[index],
                    "frames": [
                        {
                            "at_ms": starts[index],
                            "transition_ms": 0,
                            "target_value": parameter["neutral_target_value"],
                            "input_value": axes[parameter["axis_id"]]["neutral"],
                        }
                    ],
                }
                tracks[parameter_id] = track
                track["frames"].append(
                    _target_frame(parameter, starts[index], durations[index])
                )
                continue
            previous = track["last"]
            if _parameter_target_changed(previous, parameter):
                track["last"] = parameter
                track["frames"].append(
                    _target_frame(parameter, starts[index], durations[index])
                )
            else:
                track["frames"][-1]["transition_ms"] += durations[index]

        current_ids = {parameter["parameter_id"] for parameter in parameters}
        for parameter_id, track in tracks.items():
            if track["activation"] < starts[index] and parameter_id not in current_ids:
                track["frames"][-1]["transition_ms"] += durations[index]
    if not tracks:
        return None
    return [
        _output_parameter(track["template"], track["activation"], track["frames"])
        for track in tracks.values()
    ]


def _target_frame(
    parameter: Mapping[str, Any],
    at_ms: int,
    transition_ms: int,
) -> dict[str, Any]:
    frame = {
        "at_ms": at_ms,
        "transition_ms": transition_ms,
        "target_value": parameter["target_value"],
    }
    if "input_value" in parameter:
        frame["input_value"] = parameter["input_value"]
    return frame


def _parameter_target_changed(
    previous: Mapping[str, Any],
    current: Mapping[str, Any],
) -> bool:
    return (
        abs(previous["target_value"] - current["target_value"]) > 0.000001
        or abs(previous.get("input_value", 0) - current.get("input_value", 0))
        > 0.000001
    )


def _output_parameter(
    parameter: Mapping[str, Any],
    activation_at_ms: int,
    keyframes: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    result = {
        "axis_id": parameter["axis_id"],
        "parameter_id": parameter["parameter_id"],
        "activation_at_ms": activation_at_ms,
        "target_value": parameter["target_value"],
        "neutral_target_value": parameter["neutral_target_value"],
        "weight": parameter["weight"],
        "source": parameter["source"],
    }
    for field in ("input_value", "modulation", "dynamics"):
        if field in parameter:
            result[field] = deepcopy(parameter[field])
    if keyframes is not None:
        result["keyframes"] = keyframes
    return result


def _scale_timed_steps(
    durations: Sequence[int],
    target_duration_ms: int,
) -> tuple[list[int] | None, str]:
    if not durations or target_duration_ms < len(durations):
        return None, "sequence_tracks_timed_windows_too_short"
    source_extra = sum(duration - 1 for duration in durations)
    target_extra = target_duration_ms - len(durations)
    allocations: list[int] = []
    remainders: list[tuple[float, int]] = []
    for index, duration in enumerate(durations):
        exact_extra = (
            (duration - 1) * target_extra / source_extra
            if source_extra > 0
            else target_extra / len(durations)
        )
        whole = math.floor(exact_extra)
        allocations.append(1 + whole)
        remainders.append((exact_extra - whole, index))
    remaining = target_duration_ms - sum(allocations)
    for _, index in sorted(remainders, key=lambda item: (-item[0], item[1]))[:remaining]:
        allocations[index] += 1
    return allocations, ""


def _allocate_weighted_steps(weights: Sequence[int], duration_ms: int) -> list[int]:
    total_weight = sum(weights)
    starts = [0]
    elapsed_weight = weights[0]
    for index in range(1, len(weights)):
        desired = math.floor(elapsed_weight * duration_ms / total_weight + 0.5)
        earliest = starts[index - 1] + 1
        latest = duration_ms - (len(weights) - index)
        starts.append(min(max(desired, earliest), max(earliest, latest)))
        elapsed_weight += weights[index]
    return [
        (starts[index + 1] if index + 1 < len(starts) else duration_ms)
        - starts[index]
        for index in range(len(starts))
    ]


def _validate_output_keyframes(
    keyframes: Any,
    *,
    activation_at_ms: int,
    duration_ms: int,
    axis_range: tuple[float, float],
    output_range: tuple[float, float],
) -> str:
    if keyframes is None:
        return ""
    if not isinstance(keyframes, list) or not 2 <= len(keyframes) <= MAX_KEYFRAME_COUNT:
        return "keyframe_count_invalid"
    previous_at = -1
    previous_end = -1
    for index, frame in enumerate(keyframes):
        if not isinstance(frame, Mapping):
            return "keyframe_invalid"
        at = frame.get("at_ms")
        transition = frame.get("transition_ms")
        target = frame.get("target_value")
        input_value = frame.get("input_value")
        same_anchor = (
            index == 1
            and keyframes[0].get("at_ms") == activation_at_ms
            and keyframes[0].get("transition_ms") == 0
            and at == activation_at_ms
            and type(transition) is int
            and transition > 0
        )
        if (
            type(at) is not int
            or not 0 <= at <= duration_ms
            or at < previous_at
            or (at == previous_at and not same_anchor)
            or at < previous_end
            or type(transition) is not int
            or transition < 0
            or at + transition > duration_ms
            or not _finite_number(target)
            or not _in_range(target, output_range)
            or (
                "input_value" in frame
                and (
                    not _finite_number(input_value)
                    or not _in_range(input_value, axis_range)
                )
            )
        ):
            return "keyframe_invalid"
        previous_at = at
        previous_end = at + transition
    if keyframes[0].get("at_ms") != activation_at_ms or keyframes[0].get("transition_ms") != 0:
        return "keyframe_anchor_invalid"
    return ""


def _numeric_range(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(_finite_number(item) for item in value)
        or value[0] >= value[1]
    ):
        return None
    return float(value[0]), float(value[1])


def _finite_number(value: Any) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _in_range(value: int | float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())
