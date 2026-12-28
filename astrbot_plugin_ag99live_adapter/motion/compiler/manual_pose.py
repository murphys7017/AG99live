"""Compile the Web Motion Tuning single-pose input into a parameter plan."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ...protocol.schema_versions import (
    MOTION_INTENT_V4_SCHEMA_VERSION,
    PARAMETER_PLAN_V3_SCHEMA_VERSION,
    SEMANTIC_AXIS_PROFILE_SCHEMA_VERSION,
    SEMANTIC_AXIS_RELATION_GRAPH_SCHEMA_VERSION,
    SEMANTIC_MOTION_TRANSFORM_VERSION,
)
from .contracts import MotionCompileResult
from .plan_validation import validate_parameter_plan

MIN_DURATION_MS = 320
MAX_DURATION_MS = 15_000
DEFAULT_DURATION_MS = 1000
MIN_INTENSITY_SCALE = 0.5
MAX_INTENSITY_SCALE = 2.5
PROFILE_SCHEMA_VERSION = SEMANTIC_AXIS_PROFILE_SCHEMA_VERSION
RELATION_GRAPH_SCHEMA_VERSION = SEMANTIC_AXIS_RELATION_GRAPH_SCHEMA_VERSION
_INTENT_FIELDS = frozenset(
    {
        "schema_version",
        "model_id",
        "profile_id",
        "profile_revision",
        "mode",
        "emotion_label",
        "intent_tags",
        "duration_ms",
        "axis_values",
    }
)
_RESPONSE_PROFILES: dict[str, dict[str, Any]] = {
    "head": {"kind": "spring", "frequency_hz": 2.9, "damping_ratio": 0.72},
    "body": {"kind": "spring", "frequency_hz": 1.05, "damping_ratio": 0.84},
    "torso": {"kind": "spring", "frequency_hz": 1, "damping_ratio": 0.86},
    "shoulder": {"kind": "spring", "frequency_hz": 1.08, "damping_ratio": 0.84},
    "gaze": {"kind": "spring", "frequency_hz": 4.2, "damping_ratio": 0.74},
    "eye": {"kind": "spring", "frequency_hz": 4.4, "damping_ratio": 0.86},
    "brow": {"kind": "spring", "frequency_hz": 3.9, "damping_ratio": 0.78},
    "face": {"kind": "spring", "frequency_hz": 3.6, "damping_ratio": 0.78},
}


def compile_manual_pose_intent(
    payload: Any,
    *,
    profile: Mapping[str, Any],
    intensity_scale: float,
    expression_intensity: Mapping[str, Any] | None = None,
) -> MotionCompileResult:
    """Compile a strict root-level axis_values pose used by Web tuning preview."""

    reason = _validate_intent(payload, profile, intensity_scale)
    if reason:
        return _failure(reason, "intent_validation")

    axes, reason = _normalize_profile_axes(profile)
    if axes is None:
        return _failure(reason, "profile_context")

    raw_values = payload["axis_values"]
    controlled_values: dict[str, float] = {}
    for axis_id, value in raw_values.items():
        if not isinstance(axis_id, str) or axis_id not in axes:
            return _failure(
                f"semantic_axis_unknown:{_text(axis_id) or 'unknown'}",
                "axis_resolution",
            )
        axis = axes[axis_id]
        if axis["control_role"] not in {"primary", "hint"}:
            return _failure(
                f"semantic_axis_forbidden_role:{axis_id}",
                "axis_resolution",
            )
        if not _finite_number(value):
            return _failure(
                f"semantic_axis_value_invalid:{axis_id}",
                "axis_resolution",
            )
        if not axis["value_range"][0] <= value <= axis["value_range"][1]:
            return _failure(
                f"semantic_axis_value_out_of_range:{axis_id}",
                "axis_resolution",
            )
        resolved = value
        if payload["mode"] == "expressive":
            resolved = axis["neutral"] + (value - axis["neutral"]) * intensity_scale
        if (
            expression_intensity is not None
            and _valid_expression_intensity(expression_intensity)
            and expression_intensity["level"] > 0
            and payload["mode"] == "expressive"
            and _structural_group(axis["semantic_group"]) == "face"
            and axis["control_role"] in {"primary", "hint"}
            and abs(value - axis["neutral"]) > 0.0001
        ):
            direction = 1 if value > axis["neutral"] else -1
            endpoint = _clamp(
                axis["strong_range"][1 if direction > 0 else 0],
                axis["value_range"][0],
                axis["value_range"][1],
            )
            available_travel = abs(endpoint - axis["neutral"])
            travel_percent = expression_intensity[
                "primary_travel_percent"
                if axis["control_role"] == "primary"
                else "secondary_travel_percent"
            ]
            minimum_travel = available_travel * travel_percent / 100
            if minimum_travel > 0 and (endpoint - axis["neutral"]) * direction > 0:
                minimum_value = axis["neutral"] + direction * minimum_travel
                resolved = (
                    max(resolved, minimum_value)
                    if direction > 0
                    else min(resolved, minimum_value)
                )
                resolved = _clamp(
                    resolved,
                    axis["value_range"][0],
                    axis["value_range"][1],
                )
        controlled_values[axis_id] = resolved

    resolved_before_relations = dict(controlled_values)
    all_values, derived_values, reason = _resolve_relations(
        controlled_values,
        axes,
        profile["relation_graph"]["edges"],
    )
    if all_values is None:
        return _failure(reason, "relation_graph")

    resolved_mode = payload["mode"]
    if resolved_mode == "expressive" and all(
        axis["soft_range"][0] <= value <= axis["soft_range"][1]
        for axis_id, value in all_values.items()
        for axis in (axes[axis_id],)
    ):
        resolved_mode = "idle"

    timing_source = "manual" if "duration_ms" in payload else "default"
    duration_ms = (
        _rounded_clamped_duration(payload["duration_ms"])
        if timing_source == "manual"
        else DEFAULT_DURATION_MS
    )
    timing = _resolve_timing(duration_ms, resolved_mode)

    parameters: list[dict[str, Any]] = []
    semantic_axes: list[dict[str, Any]] = []
    seen_parameter_ids: set[str] = set()
    for axis_id, value in sorted(all_values.items()):
        axis = axes[axis_id]
        if not axis["parameter_bindings"]:
            return _failure(
                f"axis_parameter_binding_missing:{axis_id}",
                "parameter_binding",
            )
        source = "relation_graph" if axis_id in derived_values else "semantic_axis"
        semantic_axes.append(
            {
                "axisId": axis_id,
                "value": value,
                "neutralValue": axis["neutral"],
                "source": source,
            }
        )
        for binding in axis["parameter_bindings"]:
            parameter_id = binding["parameter_id"]
            if parameter_id in seen_parameter_ids:
                return _failure(
                    f"duplicate_parameter_binding:{parameter_id}",
                    "parameter_binding",
                )
            mapped, reason = _map_binding_value(axis, binding, value)
            if mapped is None:
                return _failure(reason, "parameter_binding")
            seen_parameter_ids.add(parameter_id)
            parameters.append(
                {
                    "axis_id": axis_id,
                    "parameter_id": parameter_id,
                    "activation_at_ms": 0,
                    "target_value": mapped["target_value"],
                    "neutral_target_value": mapped["neutral_target_value"],
                    "weight": binding["default_weight"],
                    "input_value": value,
                    "source": source,
                    "dynamics": _map_binding_dynamics(axis, binding),
                }
            )

    if not parameters:
        return _failure("parameter_binding_parameters_empty", "parameter_binding")

    emotion_label = payload["emotion_label"].strip()
    tags = list(payload["intent_tags"])
    plan_payload = {
        "schema_version": PARAMETER_PLAN_V3_SCHEMA_VERSION,
        "profile_id": profile["profile_id"],
        "profile_revision": profile["revision"],
        "model_id": profile["model_id"],
        "mode": resolved_mode,
        "emotion_label": emotion_label,
        "timing": timing,
        "parameters": parameters,
        "diagnostics": {"warnings": []},
        "summary": {
            "axis_count": len(semantic_axes),
            "parameter_count": len(parameters),
            "target_duration_ms": timing["duration_ms"],
        },
    }
    plan, reason = validate_parameter_plan(plan_payload, profile=profile)
    if plan is None:
        return _failure(reason, "plan_validation")

    compiled_motion = {
        "schemaVersion": "engine.compiled_semantic_motion.v1",
        "profileId": profile["profile_id"],
        "profileRevision": profile["revision"],
        "modelId": profile["model_id"],
        "mode": resolved_mode,
        "emotionLabel": emotion_label,
        "intentTags": tags,
        "kind": "pose",
        "axes": semantic_axes,
        "timing": {
            "timing": timing,
            "resolvedDurationMs": timing["duration_ms"],
            "timingSource": timing_source,
        },
        "diagnostics": {
            "usedActionLibrary": False,
            "compiledParameterCount": len(parameters),
            "timingSource": timing_source,
            "resolvedMode": resolved_mode,
            "intensityApplied": any(
                abs(resolved_before_relations[axis_id] - value) > 0.0001
                for axis_id, value in raw_values.items()
            ),
            "motionIntensityScale": intensity_scale,
            "semanticAxisCount": len(semantic_axes),
            "transformTrace": {
                "transformVersion": SEMANTIC_MOTION_TRANSFORM_VERSION,
                "profileRevision": profile["revision"],
                "profileHash": _text(profile.get("source_hash")),
                "rawAxes": dict(raw_values),
                "rawAxisValues": dict(raw_values),
                "resolvedAxes": resolved_before_relations,
                "derivedAxes": derived_values,
                "constrainedAxes": all_values,
                "relationAdjustments": [],
                "relationEvaluations": [],
                "compiledParameters": sorted(seen_parameter_ids),
            },
        },
    }
    return MotionCompileResult(
        plan=plan,
        reason="",
        stage="complete",
        diagnostics={
            "input_kind": "manual_pose_intent",
            "resolved_axis_count": len(semantic_axes),
            "parameter_count": len(parameters),
        },
        semantic_motion=compiled_motion,
    )


def compile_neutral_speech_pose_parameters(
    profile: Mapping[str, Any],
    axis_ids: set[str],
    existing_parameter_ids: set[str],
) -> tuple[list[dict[str, Any]] | None, str]:
    """Bind neutral parameters for internally selected speech gesture axes."""
    axes, reason = _normalize_profile_axes(profile)
    if axes is None:
        return None, reason

    parameters: list[dict[str, Any]] = []
    seen_parameter_ids = set(existing_parameter_ids)
    for axis_id in sorted(axis_ids):
        axis = axes.get(axis_id)
        if axis is None:
            return None, f"speech_gesture_semantic_binding_mismatch:{axis_id}"
        if not axis["parameter_bindings"]:
            return None, f"axis_parameter_binding_missing:{axis_id}"
        for binding in axis["parameter_bindings"]:
            parameter_id = binding["parameter_id"]
            if parameter_id in seen_parameter_ids:
                continue
            mapped, reason = _map_binding_value(axis, binding, axis["neutral"])
            if mapped is None:
                return None, reason
            seen_parameter_ids.add(parameter_id)
            parameters.append(
                {
                    "axis_id": axis_id,
                    "parameter_id": parameter_id,
                    "activation_at_ms": 0,
                    "target_value": mapped["target_value"],
                    "neutral_target_value": mapped["neutral_target_value"],
                    "weight": binding["default_weight"],
                    "input_value": axis["neutral"],
                    "source": "speech_pose",
                    "dynamics": _map_binding_dynamics(axis, binding),
                }
            )
    return parameters, ""


def apply_governed_semantic_axes(
    plan: Mapping[str, Any],
    governed_axes: list[Mapping[str, Any]],
    profile: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str]:
    """Rebind a plan after the performance governor limits semantic axes."""
    axes, reason = _normalize_profile_axes(profile)
    if axes is None:
        return None, reason
    values: dict[str, float] = {}
    for axis in governed_axes:
        axis_id = axis.get("axis_id")
        value = axis.get("value")
        if (
            not isinstance(axis_id, str)
            or axis_id not in axes
            or not _finite_number(value)
        ):
            return None, "performance_governor_axis_binding_invalid"
        values[axis_id] = float(value)

    rebound: list[dict[str, Any]] = []
    for parameter in plan.get("parameters", []):
        if not isinstance(parameter, Mapping):
            return None, "performance_governor_parameter_invalid"
        if parameter.get("source") == "speech_pose":
            rebound.append(dict(parameter))
            continue
        axis_id = parameter.get("axis_id")
        if not isinstance(axis_id, str) or axis_id not in values:
            continue
        axis = axes[axis_id]
        binding = next(
            (
                item
                for item in axis["parameter_bindings"]
                if item["parameter_id"] == parameter.get("parameter_id")
            ),
            None,
        )
        if binding is None:
            return None, (
                "performance_governor_parameter_binding_missing:"
                f"{parameter.get('parameter_id')}"
            )
        mapped, reason = _map_binding_value(axis, binding, values[axis_id])
        if mapped is None:
            return None, reason
        rebound.append(
            {
                **dict(parameter),
                "input_value": values[axis_id],
                "target_value": mapped["target_value"],
                "neutral_target_value": mapped["neutral_target_value"],
            }
        )
    return {**dict(plan), "parameters": rebound}, ""


def _validate_intent(
    payload: Any,
    profile: Mapping[str, Any],
    intensity_scale: float,
) -> str:
    if not isinstance(payload, Mapping):
        return "motion_intent_not_object"
    unknown = next((key for key in payload if key not in _INTENT_FIELDS), None)
    if unknown:
        return f"motion_intent_unknown_field:{unknown}"
    if payload.get("schema_version") != MOTION_INTENT_V4_SCHEMA_VERSION:
        return "motion_intent_invalid_schema_version"
    if profile.get("schema_version") != PROFILE_SCHEMA_VERSION:
        return "motion_profile_schema_invalid"
    if (
        payload.get("model_id") != profile.get("model_id")
        or payload.get("profile_id") != profile.get("profile_id")
        or type(payload.get("profile_revision")) is not int
        or payload.get("profile_revision") != profile.get("revision")
    ):
        return "motion_intent_profile_identity_mismatch"
    if payload.get("mode") not in {"expressive", "idle"}:
        return "motion_intent_invalid_mode"
    if not _text(payload.get("emotion_label")):
        return "motion_intent_emotion_label_empty"
    tags = payload.get("intent_tags")
    if (
        not isinstance(tags, list)
        or not 1 <= len(tags) <= 6
        or any(not _text(tag) for tag in tags)
        or len({_text(tag) for tag in tags}) != len(tags)
    ):
        return "motion_intent_intent_tags_invalid"
    values = payload.get("axis_values")
    if not isinstance(values, Mapping) or not values:
        return "motion_intent_axis_values_empty"
    if len(values) > 64:
        return "motion_intent_axis_values_too_many"
    if "duration_ms" in payload:
        duration = payload["duration_ms"]
        if not _finite_number(duration) or duration <= 0:
            return "motion_intent_duration_invalid"
    if (
        not _finite_number(intensity_scale)
        or not MIN_INTENSITY_SCALE <= intensity_scale <= MAX_INTENSITY_SCALE
    ):
        return "motion_settings_intensity_scale_invalid"
    return ""


def _normalize_profile_axes(
    profile: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]] | None, str]:
    raw_axes = profile.get("axes")
    if not isinstance(raw_axes, list) or not raw_axes:
        return None, "motion_profile_axes_invalid"
    result: dict[str, dict[str, Any]] = {}
    parameter_ids: set[str] = set()
    for raw_axis in raw_axes:
        if not isinstance(raw_axis, Mapping):
            return None, "motion_profile_axis_invalid"
        axis_id = _text(raw_axis.get("id"))
        role = _text(raw_axis.get("control_role"))
        neutral = raw_axis.get("neutral")
        value_range = _numeric_range(raw_axis.get("value_range"))
        soft_range = _numeric_range(raw_axis.get("soft_range"))
        strong_range = _numeric_range(raw_axis.get("strong_range"))
        bindings = raw_axis.get("parameter_bindings")
        semantic_group = _text(raw_axis.get("semantic_group")).lower()
        if (
            not axis_id
            or axis_id in result
            or role not in {"primary", "hint", "derived", "runtime", "ambient", "debug"}
            or not _finite_number(neutral)
            or value_range is None
            or not value_range[0] <= neutral <= value_range[1]
            or soft_range is None
            or strong_range is None
            or not isinstance(bindings, list)
        ):
            return None, f"motion_profile_axis_invalid:{axis_id or 'unknown'}"
        normalized_bindings: list[dict[str, Any]] = []
        for raw_binding in bindings:
            if not isinstance(raw_binding, Mapping):
                return None, f"motion_profile_binding_invalid:{axis_id}"
            parameter_id = _text(raw_binding.get("parameter_id"))
            input_range = _numeric_range(raw_binding.get("input_range"))
            output_range = _numeric_range(raw_binding.get("output_range"))
            weight = raw_binding.get("default_weight")
            invert = raw_binding.get("invert")
            if (
                not parameter_id
                or parameter_id in parameter_ids
                or input_range is None
                or output_range is None
                or not _finite_number(weight)
                or not 0 <= weight <= 1
                or type(invert) is not bool
            ):
                return None, f"motion_profile_binding_invalid:{axis_id}"
            parameter_ids.add(parameter_id)
            normalized_bindings.append(
                {
                    "parameter_id": parameter_id,
                    "input_range": input_range,
                    "output_range": output_range,
                    "default_weight": weight,
                    "invert": invert,
                }
            )
        dynamics = raw_axis.get("dynamics")
        if (
            not isinstance(dynamics, Mapping)
            or not _finite_number(dynamics.get("max_velocity"))
            or dynamics["max_velocity"] <= 0
            or not _finite_number(dynamics.get("max_acceleration"))
            or dynamics["max_acceleration"] <= 0
            or not _finite_number(dynamics.get("max_speech_offset_ratio"))
            or dynamics["max_speech_offset_ratio"] < 0
        ):
            return None, f"motion_profile_dynamics_invalid:{axis_id}"
        result[axis_id] = {
            "control_role": role,
            "neutral": neutral,
            "value_range": value_range,
            "soft_range": soft_range,
            "strong_range": strong_range,
            "semantic_group": semantic_group,
            "parameter_bindings": normalized_bindings,
            "dynamics": dict(dynamics),
        }

    relation_graph = profile.get("relation_graph")
    if (
        not isinstance(relation_graph, Mapping)
        or relation_graph.get("schema_version") != RELATION_GRAPH_SCHEMA_VERSION
        or not isinstance(relation_graph.get("edges"), list)
    ):
        return None, "motion_profile_relation_graph_invalid"
    for edge in relation_graph["edges"]:
        if not isinstance(edge, Mapping):
            return None, "motion_profile_relation_rule_invalid"
        edge_id = _text(edge.get("id"))
        source_axis_id = _text(edge.get("source_axis_id"))
        target_axis_id = _text(edge.get("target_axis_id"))
        if (
            not edge_id
            or edge.get("kind") not in {"derive", "bounded_ratio"}
            or edge.get("mode") not in {"same_direction", "opposite_direction"}
            or source_axis_id not in result
            or target_axis_id not in result
            or not all(
                _finite_number(edge.get(field))
                for field in ("scale", "deadzone", "max_delta")
            )
            or edge["scale"] < 0
            or edge["deadzone"] < 0
            or edge["max_delta"] < 0
        ):
            return None, f"motion_profile_relation_rule_invalid:{edge_id or 'unknown'}"
    return result, ""


def _resolve_relations(
    initial_controlled: dict[str, float],
    axes: Mapping[str, Mapping[str, Any]],
    rules: list[Any],
) -> tuple[dict[str, float] | None, dict[str, float], str]:
    explicit = dict(initial_controlled)
    previous = dict(initial_controlled)
    for _ in range(max(2, len(rules) + 2)):
        controlled = dict(explicit)
        derived: dict[str, float] = {}
        all_values = dict(controlled)
        for axis_id, value in tuple(all_values.items()):
            axis = axes[axis_id]
            all_values[axis_id] = _clamp(
                value, axis["value_range"][0], axis["value_range"][1]
            )
            controlled[axis_id] = all_values[axis_id]

        for rule in rules:
            source_id = rule["source_axis_id"]
            target_id = rule["target_axis_id"]
            source_axis = axes[source_id]
            target_axis = axes[target_id]
            source_value = previous.get(source_id)
            if source_value is None:
                continue
            source_delta = source_value - source_axis["neutral"]
            target_value = all_values.get(target_id)
            direction = -1 if rule["mode"] == "opposite_direction" else 1

            if rule["kind"] == "derive":
                if target_id in controlled or abs(source_delta) <= rule["deadzone"]:
                    continue
                candidate = target_axis["neutral"] + source_delta * rule["scale"] * direction
                candidate = target_axis["neutral"] + _clamp(
                    candidate - target_axis["neutral"],
                    -rule["max_delta"],
                    rule["max_delta"],
                )
                target_value = _clamp(
                    candidate,
                    target_axis["value_range"][0],
                    target_axis["value_range"][1],
                )
                derived[target_id] = target_value
                all_values[target_id] = target_value
                continue

            if target_value is None:
                if abs(source_delta) <= rule["deadzone"]:
                    continue
                candidate = target_axis["neutral"] + source_delta * rule["scale"] * direction
                candidate = target_axis["neutral"] + _clamp(
                    candidate - target_axis["neutral"],
                    -rule["max_delta"],
                    rule["max_delta"],
                )
                target_value = _clamp(
                    candidate,
                    target_axis["value_range"][0],
                    target_axis["value_range"][1],
                )
                derived[target_id] = target_value
                all_values[target_id] = target_value
                continue

            # A primary axis explicitly authored by the provider is the
            # requested pose. A follow relation may fill a missing target,
            # but must not rewrite that explicit value.
            if target_id in explicit and target_axis["control_role"] == "primary":
                continue

            target_delta = target_value - target_axis["neutral"]
            hard_cap = _resolve_hard_cap(target_axis, rule["deadzone"], rule["max_delta"])
            direction_mismatch = (
                source_delta != 0
                and target_delta != 0
                and source_delta * target_delta * direction < 0
            )
            if direction_mismatch:
                limit = min(
                    hard_cap * 0.5,
                    max(
                        rule["deadzone"] * 0.6,
                        abs(source_delta) * (rule["scale"] * 0.35)
                        + rule["deadzone"] * 0.5,
                    ),
                )
            else:
                limit = min(
                    hard_cap,
                    max(rule["deadzone"], abs(source_delta) * rule["scale"] + rule["deadzone"]),
                )
            constrained = target_axis["neutral"] + _clamp(
                target_delta, -limit, limit
            )
            constrained = _clamp(
                constrained,
                target_axis["value_range"][0],
                target_axis["value_range"][1],
            )
            if abs(constrained - target_value) > 0.0001:
                all_values[target_id] = constrained
                if target_id in controlled:
                    controlled[target_id] = constrained
                else:
                    derived[target_id] = constrained

        for axis_id, value in tuple(all_values.items()):
            axis = axes[axis_id]
            constrained = _clamp(value, axis["value_range"][0], axis["value_range"][1])
            all_values[axis_id] = constrained
            if axis_id in controlled:
                controlled[axis_id] = constrained
            else:
                derived[axis_id] = constrained

        if _axis_values_equal(previous, all_values):
            return all_values, derived, ""
        previous = all_values
    return None, {}, "semantic_axis_relation_resolution_exhausted"


def _map_binding_value(
    axis: Mapping[str, Any],
    binding: Mapping[str, Any],
    value: float,
) -> tuple[dict[str, float] | None, str]:
    input_min, input_max = binding["input_range"]
    output_min, output_max = binding["output_range"]
    if input_min == input_max:
        return None, f"binding_input_range_zero:{binding['parameter_id']}"
    if not input_min <= value <= input_max:
        return None, f"binding_input_value_out_of_range:{binding['parameter_id']}"
    ratio = (value - input_min) / (input_max - input_min)
    effective_ratio = 1 - ratio if binding["invert"] else ratio
    target = output_min + (output_max - output_min) * effective_ratio
    neutral = axis["neutral"]
    neutral_ratio = (neutral - input_min) / (input_max - input_min)
    neutral_ratio = 1 - neutral_ratio if binding["invert"] else neutral_ratio
    neutral_target = output_min + (output_max - output_min) * neutral_ratio
    if not _finite_number(target) or not _finite_number(neutral_target):
        return None, f"binding_target_not_finite:{binding['parameter_id']}"
    return {"target_value": target, "neutral_target_value": neutral_target}, ""


def _map_binding_dynamics(
    axis: Mapping[str, Any],
    binding: Mapping[str, Any],
) -> dict[str, Any]:
    input_span = abs(binding["input_range"][1] - binding["input_range"][0])
    output_span = abs(binding["output_range"][1] - binding["output_range"][0])
    output_per_input = output_span / input_span if input_span > 0 else 0
    dynamics = axis["dynamics"]
    response = _RESPONSE_PROFILES.get(
        axis["semantic_group"],
        {"kind": "bounded"},
    )
    return {
        "max_velocity": dynamics["max_velocity"] * output_per_input,
        "max_acceleration": dynamics["max_acceleration"] * output_per_input,
        "max_speech_offset": output_span * dynamics["max_speech_offset_ratio"],
        "response": dict(response),
    }


def _resolve_timing(duration_ms: int, mode: str) -> dict[str, int]:
    if mode == "idle":
        duration_ms = max(480, min(duration_ms, 2200))
        blend_in = min(420, max(180, _round_like_javascript(duration_ms * 0.24)))
        blend_out = min(360, max(160, _round_like_javascript(duration_ms * 0.18)))
        transition_budget = duration_ms - 120
        if blend_in + blend_out > transition_budget:
            total = blend_in + blend_out
            blend_in = max(
                80,
                _round_like_javascript(blend_in * transition_budget / total),
            )
            blend_out = max(80, transition_budget - blend_in)
        return {
            "duration_ms": duration_ms,
            "blend_in_ms": blend_in,
            "hold_ms": max(120, duration_ms - blend_in - blend_out),
            "blend_out_ms": blend_out,
        }

    blend_in = max(80, min(_round_like_javascript(duration_ms * 0.18), 360))
    blend_out = max(120, min(_round_like_javascript(duration_ms * 0.25), 520))
    hold = duration_ms - blend_in - blend_out
    if hold < 120:
        shortage = 120 - hold
        reduce_out = min(shortage, max(blend_out - 120, 0))
        blend_out -= reduce_out
        shortage -= reduce_out
        blend_in = max(80, blend_in - shortage)
        hold = max(120, duration_ms - blend_in - blend_out)
    return {
        "duration_ms": duration_ms,
        "blend_in_ms": blend_in,
        "hold_ms": hold,
        "blend_out_ms": blend_out,
    }


def _rounded_clamped_duration(value: int | float) -> int:
    return max(
        MIN_DURATION_MS,
        min(MAX_DURATION_MS, _round_like_javascript(value)),
    )


def _round_like_javascript(value: float) -> int:
    return math.floor(value + 0.5)


def _resolve_hard_cap(
    axis: Mapping[str, Any],
    deadzone: float,
    max_delta: float,
) -> float:
    strong_range = axis["strong_range"]
    if strong_range is None:
        return max_delta
    strong_span = max(
        abs(strong_range[1] - axis["neutral"]),
        abs(axis["neutral"] - strong_range[0]),
    )
    return max(max_delta, strong_span + min(deadzone, 6))


def _axis_values_equal(left: Mapping[str, float], right: Mapping[str, float]) -> bool:
    return left.keys() == right.keys() and all(
        abs(left[key] - right[key]) <= 1e-6 for key in left
    )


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


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, value))


def _valid_expression_intensity(value: Mapping[str, Any]) -> bool:
    level = value.get("level")
    peak_score = value.get("peak_score")
    primary = value.get("primary_travel_percent")
    secondary = value.get("secondary_travel_percent")
    if (
        type(level) is not int
        or not 0 <= level <= 3
        or type(peak_score) is not int
        or not 0 <= peak_score <= 10
        or type(primary) is not int
        or not 0 <= primary <= 100
        or type(secondary) is not int
        or not 0 <= secondary <= 100
    ):
        return False
    return (
        (level == 0 and primary == 0 and secondary == 0)
        or (level > 0 and primary > 0 and secondary > 0)
    )


def _structural_group(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in {"eye", "mouth", "brow", "face"}:
        return "face"
    if normalized in {"body", "torso", "shoulder"}:
        return "body"
    if normalized in {"gaze", "head"}:
        return normalized
    return ""


def _failure(reason: str, stage: str) -> MotionCompileResult:
    return MotionCompileResult(
        plan=None,
        reason=reason,
        stage=stage,
        diagnostics={"input_kind": "manual_pose_intent"},
    )
