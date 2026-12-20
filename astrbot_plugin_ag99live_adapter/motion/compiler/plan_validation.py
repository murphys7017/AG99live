"""Strict Adapter-side validation for engine.parameter_plan.v3."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

from ...protocol.schema_versions import PARAMETER_PLAN_V3_SCHEMA_VERSION

_MISSING = object()
MIN_DURATION_MS = 320
MAX_DURATION_MS = 15_000
MAX_KEYFRAME_COUNT = MAX_DURATION_MS + 1
CURVE_PRESETS = frozenset(
    {
        "smooth_hold",
        "snap_hold_soft_release",
        "slow_build_quick_release",
        "pulse_settle",
        "breathing_swell",
    }
)
PLAN_SOURCES = frozenset(
    {
        "semantic_axis",
        "relation_graph",
        "speech_pose",
        "expression",
        "continuity",
        "manual",
    }
)
SPEECH_GESTURE_PRESETS = frozenset(
    {"calm_explain", "lively_chat", "gentle_support", "emphatic"}
)

_ROOT_FIELDS = frozenset(
    {
        "schema_version",
        "profile_id",
        "profile_revision",
        "model_id",
        "mode",
        "emotion_label",
        "resource",
        "timing",
        "parameters",
        "diagnostics",
        "summary",
    }
)
_TIMING_FIELDS = frozenset(
    {"duration_ms", "blend_in_ms", "hold_ms", "blend_out_ms", "curve_preset"}
)
_RESOURCE_FIELDS = frozenset(
    {"kind", "resource_id", "expression_id", "parameter_ids"}
)
_PARAMETER_FIELDS = frozenset(
    {
        "axis_id",
        "parameter_id",
        "activation_at_ms",
        "target_value",
        "neutral_target_value",
        "weight",
        "input_value",
        "source",
        "keyframes",
        "modulation",
        "dynamics",
    }
)
_KEYFRAME_FIELDS = frozenset(
    {"at_ms", "transition_ms", "target_value", "input_value"}
)
_MODULATION_FIELDS = frozenset(
    {"kind", "preset", "amplitude", "direction", "delay_ms", "points"}
)
_MODULATION_POINT_FIELDS = frozenset({"at_ms", "transition_ms", "value"})
_DYNAMICS_FIELDS = frozenset(
    {"max_velocity", "max_acceleration", "max_speech_offset", "response"}
)
_SUMMARY_FIELDS = frozenset(
    {
        "axis_count",
        "parameter_count",
        "target_duration_ms",
        "active_groups",
        "skeleton_groups",
        "skeleton_groups_present",
        "missing_skeleton_groups",
        "max_delta_from_neutral",
        "neutralish_axis_count",
        "expressive_axis_count",
        "neutralish_axes",
        "expressive_axes",
        "outside_soft_range_axes",
        "pose_descriptors",
    }
)


def validate_parameter_plan(
    payload: Any,
    *,
    profile: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """Normalize and validate a plan against the exact active Profile snapshot."""

    if not isinstance(payload, Mapping):
        return None, "parameter_plan_v3_not_object"
    unknown = _find_unknown_field(payload)
    if unknown:
        return None, f"parameter_plan_v3.unknown_field:{unknown}"
    if _text(payload.get("schema_version")) != PARAMETER_PLAN_V3_SCHEMA_VERSION:
        return None, "parameter_plan_v3.invalid_schema_version"

    expected_model_id = _text(profile.get("model_id"))
    expected_profile_id = _text(profile.get("profile_id"))
    expected_revision = profile.get("revision")
    model_id = _text(payload.get("model_id"))
    profile_id = _text(payload.get("profile_id"))
    revision = payload.get("profile_revision")
    if (
        not expected_model_id
        or not expected_profile_id
        or type(expected_revision) is not int
        or expected_revision <= 0
        or (model_id, profile_id, revision)
        != (expected_model_id, expected_profile_id, expected_revision)
    ):
        return None, "parameter_plan_v3.profile_identity_mismatch"

    mode = _text(payload.get("mode")).lower()
    if mode not in {"idle", "expressive"}:
        return None, "parameter_plan_v3.invalid_mode"
    timing, reason = _normalize_timing(payload.get("timing"))
    if timing is None:
        return None, reason

    bindings = _profile_parameter_bindings(profile)
    if bindings is None:
        return None, "parameter_plan_v3.profile_bindings_invalid"
    raw_parameters = payload.get("parameters")
    if not isinstance(raw_parameters, list) or not raw_parameters:
        return None, "parameter_plan_v3.parameters_empty"
    if len(raw_parameters) > len(bindings):
        return None, "parameter_plan_v3.parameter_count_exceeds_profile_bindings"

    parameters: list[dict[str, Any]] = []
    parameter_ids: set[str] = set()
    for item in raw_parameters:
        parameter, reason = _normalize_parameter(
            item,
            duration_ms=timing["duration_ms"],
            profile_bindings=bindings,
            seen_parameter_ids=parameter_ids,
        )
        if parameter is None:
            return None, reason
        parameters.append(parameter)

    emotion_label = _text(payload.get("emotion_label"))
    if not emotion_label:
        return None, "parameter_plan_v3.emotion_label_empty"
    resource, reason = _normalize_resource(payload.get("resource"))
    if reason:
        return None, reason
    if resource is not None:
        conflicts = sorted(set(resource["parameter_ids"]) & parameter_ids)
        if conflicts:
            return (
                None,
                "parameter_plan_v3.expression_resource_conflict:"
                + ",".join(conflicts),
            )

    plan = {
        "schema_version": PARAMETER_PLAN_V3_SCHEMA_VERSION,
        "profile_id": profile_id,
        "profile_revision": revision,
        "model_id": model_id,
        "mode": mode,
        "emotion_label": emotion_label,
        "timing": timing,
        "parameters": parameters,
    }
    if resource is not None:
        plan["resource"] = resource
    diagnostics = _normalize_diagnostics(payload.get("diagnostics", _MISSING))
    if diagnostics is not None:
        plan["diagnostics"] = diagnostics
    summary = _normalize_summary(payload.get("summary", _MISSING))
    if summary is not None:
        plan["summary"] = summary
    return plan, ""


def _find_unknown_field(payload: Mapping[str, Any]) -> str | None:
    for field in payload:
        if field not in _ROOT_FIELDS:
            return f"plan.{field}"

    timing = payload.get("timing")
    if isinstance(timing, Mapping):
        unknown = _first_unknown(timing, _TIMING_FIELDS, "plan.timing")
        if unknown:
            return unknown

    resource = payload.get("resource")
    if isinstance(resource, Mapping):
        unknown = _first_unknown(resource, _RESOURCE_FIELDS, "plan.resource")
        if unknown:
            return unknown

    diagnostics = payload.get("diagnostics")
    if isinstance(diagnostics, Mapping):
        unknown = _first_unknown(
            diagnostics,
            frozenset({"warnings"}),
            "plan.diagnostics",
        )
        if unknown:
            return unknown

    summary = payload.get("summary")
    if isinstance(summary, Mapping):
        unknown = _first_unknown(summary, _SUMMARY_FIELDS, "plan.summary")
        if unknown:
            return unknown

    parameters = payload.get("parameters")
    if isinstance(parameters, list):
        for index, item in enumerate(parameters):
            if not isinstance(item, Mapping):
                continue
            path = f"plan.parameters[{index}]"
            unknown = _first_unknown(item, _PARAMETER_FIELDS, path)
            if unknown:
                return unknown
            keyframes = item.get("keyframes")
            if isinstance(keyframes, list):
                for keyframe_index, keyframe in enumerate(keyframes):
                    if isinstance(keyframe, Mapping):
                        unknown = _first_unknown(
                            keyframe,
                            _KEYFRAME_FIELDS,
                            f"{path}.keyframes[{keyframe_index}]",
                        )
                        if unknown:
                            return unknown
            modulation = item.get("modulation")
            if isinstance(modulation, Mapping):
                unknown = _first_unknown(
                    modulation,
                    _MODULATION_FIELDS,
                    f"{path}.modulation",
                )
                if unknown:
                    return unknown
                points = modulation.get("points")
                if isinstance(points, list):
                    for point_index, point in enumerate(points):
                        if isinstance(point, Mapping):
                            unknown = _first_unknown(
                                point,
                                _MODULATION_POINT_FIELDS,
                                f"{path}.modulation.points[{point_index}]",
                            )
                            if unknown:
                                return unknown
            dynamics = item.get("dynamics")
            if isinstance(dynamics, Mapping):
                unknown = _first_unknown(
                    dynamics,
                    _DYNAMICS_FIELDS,
                    f"{path}.dynamics",
                )
                if unknown:
                    return unknown
                response = dynamics.get("response")
                if isinstance(response, Mapping):
                    response_fields = (
                        frozenset({"kind"})
                        if response.get("kind") == "bounded"
                        else frozenset({"kind", "frequency_hz", "damping_ratio"})
                    )
                    unknown = _first_unknown(
                        response,
                        response_fields,
                        f"{path}.dynamics.response",
                    )
                    if unknown:
                        return unknown
    return None


def _first_unknown(
    value: Mapping[str, Any],
    allowed: frozenset[str],
    path: str,
) -> str | None:
    field = next((item for item in value if item not in allowed), None)
    return f"{path}.{field}" if field is not None else None


def _normalize_timing(value: Any) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.invalid_timing"
    duration = value.get("duration_ms")
    blend_in = value.get("blend_in_ms")
    hold = value.get("hold_ms")
    blend_out = value.get("blend_out_ms")
    if not all(type(item) is int for item in (duration, blend_in, hold, blend_out)):
        return None, "parameter_plan_v3.invalid_timing"
    if (
        duration < MIN_DURATION_MS
        or duration > MAX_DURATION_MS
        or min(blend_in, hold, blend_out) < 0
        or blend_in + hold + blend_out != duration
    ):
        return None, "parameter_plan_v3.invalid_timing"
    curve_preset = value.get("curve_preset")
    if curve_preset is not None and (
        not isinstance(curve_preset, str) or curve_preset not in CURVE_PRESETS
    ):
        return None, "parameter_plan_v3.invalid_timing"
    result = {
        "duration_ms": duration,
        "blend_in_ms": blend_in,
        "hold_ms": hold,
        "blend_out_ms": blend_out,
    }
    if curve_preset is not None:
        result["curve_preset"] = curve_preset
    return result, ""


def _normalize_parameter(
    value: Any,
    *,
    duration_ms: int,
    profile_bindings: dict[
        str,
        tuple[str, tuple[float, float], tuple[float, float]],
    ],
    seen_parameter_ids: set[str],
) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.parameter_not_object"
    axis_id = _text(value.get("axis_id"))
    parameter_id = _text(value.get("parameter_id"))
    activation = value.get("activation_at_ms")
    target = value.get("target_value")
    neutral = value.get("neutral_target_value")
    weight = value.get("weight")
    input_value = value.get("input_value", _MISSING)
    if not axis_id or not parameter_id:
        return None, "parameter_plan_v3.parameter_id_empty"
    if type(activation) is not int or not 0 <= activation <= duration_ms:
        return None, "parameter_plan_v3.activation_at_ms_invalid"
    if parameter_id in seen_parameter_ids:
        return None, f"parameter_plan_v3.duplicate_parameter:{parameter_id}"
    binding = profile_bindings.get(parameter_id)
    if binding is None:
        return None, f"parameter_plan_v3.parameter_not_bound:{parameter_id}"
    bound_axis_id, axis_range, output_range = binding
    if axis_id != bound_axis_id:
        return None, f"parameter_plan_v3.parameter_axis_mismatch:{parameter_id}"
    if not _finite_number(target) or not _finite_number(weight):
        return None, "parameter_plan_v3.parameter_not_number"
    if not 0 <= weight <= 1:
        return None, "parameter_plan_v3.weight_out_of_range"
    if (
        not _in_range(target, output_range)
        or not _finite_number(neutral)
        or not _in_range(neutral, output_range)
    ):
        return None, "parameter_plan_v3.parameter_value_out_of_range"
    if input_value is not _MISSING and (
        not _finite_number(input_value) or not _in_range(input_value, axis_range)
    ):
        return None, "parameter_plan_v3.input_value_not_number"
    source = _text(value.get("source"))
    if source not in PLAN_SOURCES:
        return None, "parameter_plan_v3.invalid_parameter_source"

    keyframes, reason = _normalize_keyframes(
        value.get("keyframes", _MISSING),
        duration_ms=duration_ms,
        activation_at_ms=activation,
        axis_range=axis_range,
        output_range=output_range,
    )
    if reason:
        return None, reason
    modulation, reason = _normalize_modulation(
        value.get("modulation", _MISSING),
        duration_ms=duration_ms,
    )
    if reason:
        return None, reason
    dynamics, reason = _normalize_dynamics(value.get("dynamics", _MISSING))
    if reason:
        return None, reason
    if modulation is not None and dynamics is None:
        return None, "parameter_plan_v3.invalid_modulation"

    seen_parameter_ids.add(parameter_id)
    result: dict[str, Any] = {
        "axis_id": axis_id,
        "parameter_id": parameter_id,
        "activation_at_ms": activation,
        "target_value": target,
        "neutral_target_value": neutral,
        "weight": weight,
        "source": source,
    }
    if input_value is not _MISSING:
        result["input_value"] = input_value
    if keyframes is not None:
        result["keyframes"] = keyframes
    if modulation is not None:
        result["modulation"] = modulation
    if dynamics is not None:
        result["dynamics"] = dynamics
    return result, ""


def _normalize_keyframes(
    value: Any,
    *,
    duration_ms: int,
    activation_at_ms: int,
    axis_range: tuple[float, float],
    output_range: tuple[float, float],
) -> tuple[list[dict[str, Any]] | None, str]:
    if value is _MISSING:
        return None, ""
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_KEYFRAME_COUNT:
        return None, "parameter_plan_v3.invalid_keyframes"
    result: list[dict[str, Any]] = []
    previous_at = -1
    previous_end = -1
    for item in value:
        if not isinstance(item, Mapping):
            return None, "parameter_plan_v3.invalid_keyframes"
        at = item.get("at_ms")
        transition = item.get("transition_ms")
        target = item.get("target_value")
        input_value = item.get("input_value", _MISSING)
        same_anchor = (
            len(result) == 1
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
                input_value is not _MISSING
                and (
                    not _finite_number(input_value)
                    or not _in_range(input_value, axis_range)
                )
            )
        ):
            return None, "parameter_plan_v3.invalid_keyframes"
        frame = {
            "at_ms": at,
            "transition_ms": transition,
            "target_value": target,
        }
        if input_value is not _MISSING:
            frame["input_value"] = input_value
        result.append(frame)
        previous_at = at
        previous_end = at + transition
    if result[0]["at_ms"] != activation_at_ms or result[0]["transition_ms"] != 0:
        return None, "parameter_plan_v3.invalid_keyframes"
    return result, ""


def _normalize_modulation(
    value: Any,
    *,
    duration_ms: int,
) -> tuple[dict[str, Any] | None, str]:
    if value is _MISSING:
        return None, ""
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.invalid_modulation"
    preset = _text(value.get("preset"))
    delay = value.get("delay_ms")
    direction = value.get("direction")
    amplitude = value.get("amplitude")
    points = value.get("points")
    if (
        _text(value.get("kind")) != "speech_gesture_track"
        or preset not in SPEECH_GESTURE_PRESETS
        or not _finite_number(amplitude)
        or amplitude < 0
        or direction not in (-1, 1)
        or type(delay) is not int
        or not 0 <= delay <= 600
        or not isinstance(points, list)
        or not 3 <= len(points) <= 8
    ):
        return None, "parameter_plan_v3.invalid_modulation"
    normalized_points: list[dict[str, Any]] = []
    previous_at = -1
    previous_end = -1
    for point in points:
        if not isinstance(point, Mapping):
            return None, "parameter_plan_v3.invalid_modulation"
        at = point.get("at_ms")
        transition = point.get("transition_ms")
        point_value = point.get("value")
        if (
            type(at) is not int
            or at < 0
            or at <= previous_at
            or at < previous_end
            or type(transition) is not int
            or transition < 0
            or at + transition + delay > duration_ms
            or not _finite_number(point_value)
            or not -1 <= point_value <= 1
        ):
            return None, "parameter_plan_v3.invalid_modulation"
        normalized_points.append(
            {"at_ms": at, "transition_ms": transition, "value": point_value}
        )
        previous_at = at
        previous_end = at + transition
    first = normalized_points[0]
    if (
        first["at_ms"] != 0
        or first["transition_ms"] != 0
        or first["value"] != 0
    ):
        return None, "parameter_plan_v3.invalid_modulation"
    return (
        {
            "kind": "speech_gesture_track",
            "preset": preset,
            "amplitude": amplitude,
            "direction": direction,
            "delay_ms": delay,
            "points": normalized_points,
        },
        "",
    )


def _normalize_dynamics(value: Any) -> tuple[dict[str, Any] | None, str]:
    if value is _MISSING:
        return None, ""
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.invalid_dynamics"
    velocity = value.get("max_velocity")
    acceleration = value.get("max_acceleration")
    speech_offset = value.get("max_speech_offset")
    response = value.get("response")
    if (
        not _finite_number(velocity)
        or velocity <= 0
        or not _finite_number(acceleration)
        or acceleration <= 0
        or not _finite_number(speech_offset)
        or speech_offset < 0
    ):
        return None, "parameter_plan_v3.invalid_dynamics"
    normalized_response, reason = _normalize_response(response)
    if normalized_response is None:
        return None, reason
    return (
        {
            "max_velocity": velocity,
            "max_acceleration": acceleration,
            "max_speech_offset": speech_offset,
            "response": normalized_response,
        },
        "",
    )


def _normalize_response(value: Any) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.invalid_dynamics"
    kind = _text(value.get("kind"))
    if kind == "bounded":
        return {"kind": "bounded"}, ""
    frequency = value.get("frequency_hz")
    damping = value.get("damping_ratio")
    if (
        kind != "spring"
        or not _finite_number(frequency)
        or not 0 < frequency <= 10
        or not _finite_number(damping)
        or not 0.5 <= damping < 1
    ):
        return None, "parameter_plan_v3.invalid_dynamics"
    return {"kind": "spring", "frequency_hz": frequency, "damping_ratio": damping}, ""


def _normalize_resource(value: Any) -> tuple[dict[str, Any] | None, str]:
    if value is None:
        return None, ""
    if not isinstance(value, Mapping):
        return None, "parameter_plan_v3.resource_invalid"
    resource_id = _text(value.get("resource_id"))
    expression_id = _text(value.get("expression_id"))
    raw_ids = value.get("parameter_ids")
    if (
        _text(value.get("kind")) != "expression"
        or not resource_id
        or not expression_id
        or not isinstance(raw_ids, list)
    ):
        return None, "parameter_plan_v3.resource_invalid"
    parameter_ids = _string_list(raw_ids)
    if not parameter_ids:
        return None, "parameter_plan_v3.resource_invalid"
    return (
        {
            "kind": "expression",
            "resource_id": resource_id,
            "expression_id": expression_id,
            "parameter_ids": parameter_ids,
        },
        "",
    )


def _profile_parameter_bindings(
    profile: Mapping[str, Any],
) -> dict[str, tuple[str, tuple[float, float], tuple[float, float]]] | None:
    axes = profile.get("axes")
    if not isinstance(axes, list):
        return None
    result: dict[str, tuple[str, tuple[float, float], tuple[float, float]]] = {}
    for axis in axes:
        if not isinstance(axis, Mapping):
            return None
        axis_id = _text(axis.get("id"))
        axis_range = _numeric_range(axis.get("value_range"))
        bindings = axis.get("parameter_bindings")
        if not axis_id or axis_range is None or not isinstance(bindings, list):
            return None
        for binding in bindings:
            if not isinstance(binding, Mapping):
                return None
            parameter_id = _text(binding.get("parameter_id"))
            output_range = _numeric_range(binding.get("output_range"))
            if not parameter_id or output_range is None or parameter_id in result:
                return None
            result[parameter_id] = (axis_id, axis_range, output_range)
    return result or None


def _normalize_diagnostics(value: Any) -> dict[str, Any] | None:
    if value is _MISSING or not isinstance(value, Mapping):
        return None
    warnings = value.get("warnings")
    return {"warnings": _string_list(warnings)} if isinstance(warnings, list) else {}


def _normalize_summary(value: Any) -> dict[str, Any] | None:
    if value is _MISSING or not isinstance(value, Mapping):
        return None
    result: dict[str, Any] = {}
    for field in (
        "axis_count",
        "parameter_count",
        "target_duration_ms",
        "neutralish_axis_count",
        "expressive_axis_count",
    ):
        number = value.get(field)
        if _finite_number(number):
            result[field] = math.floor(number + 0.5)
    maximum_delta = value.get("max_delta_from_neutral")
    if _finite_number(maximum_delta):
        result["max_delta_from_neutral"] = maximum_delta
    for field in (
        "active_groups",
        "skeleton_groups",
        "skeleton_groups_present",
        "missing_skeleton_groups",
        "neutralish_axes",
        "expressive_axes",
        "outside_soft_range_axes",
        "pose_descriptors",
    ):
        values = _string_list(value.get(field))
        if values:
            result[field] = values
    return result


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _text(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _finite_number(value: Any) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _numeric_range(value: Any) -> tuple[float, float] | None:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(_finite_number(item) for item in value)
        or value[0] >= value[1]
    ):
        return None
    return float(value[0]), float(value[1])


def _in_range(value: int | float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]
