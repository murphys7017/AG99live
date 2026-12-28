from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ...live2d.semantic_axis_profile import get_model_ardy_body_mapping
from ...protocol.schema_versions import BODY_MOTION_TRACK_SCHEMA_VERSION
from .normalizer import (
    BODY_FEATURE_ROTATIONS,
    BODY_MOTION_FEATURE_SCHEMA,
    BodyMotionFeatureTrack,
    normalize_ardy_chunk,
)
from .service_client import (
    ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
    ARDY_CHUNK_SCHEMA,
    ARDY_FPS,
    ARDY_FRAME_COUNT,
    ArdyMotionError,
    ValidatedArdyChunk,
    normalize_ardy_angle_mapping_scale,
)

# Initial preview scale only; Mk6 direction and amplitude still need visual calibration.
BODY_AXIS_REFERENCE_DEGREES = 45.0
ARDY_LIVE2D_MAPPING_SCHEMA = "ag99.ardy_live2d_mapping.v1"
BODY_FEATURE_AXIS_IDS = frozenset(BODY_FEATURE_ROTATIONS)
ResolvedBodyAxis = tuple[Mapping[str, Any], list[dict[str, Any]]]


def retarget_ardy_chunk(
    chunk: ValidatedArdyChunk,
    semantic_profile: Mapping[str, Any],
    *,
    angle_mapping_scale: float = ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
) -> dict[str, Any]:
    return retarget_body_motion_features(
        normalize_ardy_chunk(chunk),
        semantic_profile,
        angle_mapping_scale=angle_mapping_scale,
    )


def retarget_body_motion_features(
    features: BodyMotionFeatureTrack,
    semantic_profile: Mapping[str, Any],
    *,
    angle_mapping_scale: float = ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
) -> dict[str, Any]:
    track, _ = retarget_body_motion_features_with_diagnostics(
        features,
        semantic_profile,
        angle_mapping_scale=angle_mapping_scale,
    )
    return track


def retarget_body_motion_features_with_diagnostics(
    features: BodyMotionFeatureTrack,
    semantic_profile: Mapping[str, Any],
    *,
    angle_mapping_scale: float = ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    normalized_mapping_scale = normalize_ardy_angle_mapping_scale(
        angle_mapping_scale
    )
    model_id = _required_string(semantic_profile.get("model_id"), "profile_model_id")
    profile_id = _required_string(semantic_profile.get("profile_id"), "profile_id")
    revision = semantic_profile.get("revision")
    if type(revision) is not int or revision <= 0:
        raise ArdyMotionError("ardy_profile_revision_invalid")
    if (
        features.schema_version != BODY_MOTION_FEATURE_SCHEMA
        or features.source_schema != ARDY_CHUNK_SCHEMA
        or features.fps != ARDY_FPS
        or features.frame_count != ARDY_FRAME_COUNT
        or features.source_start_frame < 0
    ):
        raise ArdyMotionError("ardy_body_motion_features_invalid")
    if set(features.spine_segment_values_degrees) != {
        "Spine", "Spine1", "Spine2", "Spine3"
    }:
        raise ArdyMotionError("ardy_body_motion_spine_segments_invalid")
    for joint_name, axes in features.spine_segment_values_degrees.items():
        if set(axes) != {"yaw", "pitch", "roll"} or any(
            len(values) != features.frame_count
            or any(not math.isfinite(value) for value in values)
            for values in axes.values()
        ):
            raise ArdyMotionError(
                f"ardy_body_motion_spine_segment_{joint_name}_invalid"
            )

    resolved_axes = resolve_body_axis_bindings(semantic_profile)
    model_mapping = _resolve_model_mapping(semantic_profile.get("model_id"))
    profile_channels = {
        axis_id: resolved_axes[axis_id]
        for axis_id in features.values_degrees
        if axis_id in resolved_axes
    }
    if not profile_channels:
        raise ArdyMotionError("ardy_profile_has_no_supported_body_axes")

    channels: list[dict[str, Any]] = []
    used_parameter_ids: set[str] = set()
    axis_diagnostics: dict[str, dict[str, Any]] = {}
    for axis_id, (axis, bindings) in profile_channels.items():
        angles = _mapped_axis_angles(features, axis_id, model_mapping)
        if (
            len(angles) != features.frame_count
            or any(not math.isfinite(angle) for angle in angles)
        ):
            raise ArdyMotionError(f"ardy_body_motion_feature_{axis_id}_invalid")
        peak_frame_index = max(
            range(len(angles)),
            key=lambda index: abs(angles[index]),
        )
        parameter_diagnostics: dict[str, dict[str, Any]] = {}
        for binding in bindings:
            parameter_id = binding["parameter_id"]
            if parameter_id in used_parameter_ids:
                raise ArdyMotionError("ardy_profile_parameter_binding_duplicate")
            used_parameter_ids.add(parameter_id)
            values: list[float] = []
            reference_clipped = False
            binding_input_clipped = False
            for angle in angles:
                axis_value, angle_was_clipped = _angle_to_axis_value(
                    axis,
                    angle,
                    normalized_mapping_scale,
                )
                target, binding_was_clipped = _map_binding_target(
                    binding,
                    axis_value,
                )
                values.append(target)
                reference_clipped = reference_clipped or angle_was_clipped
                binding_input_clipped = (
                    binding_input_clipped or binding_was_clipped
                )
            channels.append(
                {
                    "axis_id": axis_id,
                    "parameter_id": parameter_id,
                    "weight": binding["weight"],
                    "values": values,
                }
            )
            parameter_diagnostics[parameter_id] = {
                "first_value": values[0],
                "peak_value": values[peak_frame_index],
                "minimum": min(values),
                "maximum": max(values),
                "reference_clipped": reference_clipped,
                "binding_input_clipped": binding_input_clipped,
                "clipped": reference_clipped or binding_input_clipped,
            }
        axis_diagnostics[axis_id] = {
            "first_frame_degrees": angles[0],
            "peak_frame_index": peak_frame_index,
            "peak_source_frame": features.source_start_frame + peak_frame_index,
            "peak_degrees": angles[peak_frame_index],
            "peak_magnitude_degrees": abs(angles[peak_frame_index]),
            "mapping_scale": model_mapping["axis_scales"].get(axis_id, 1.0),
            "head_body_coupling": (
                model_mapping["head_body_coupling"][
                    "body_pitch_from_head_pitch"
                ]
                if axis_id == "body_pitch"
                else 0.0
            ),
            "parameters": parameter_diagnostics,
        }

    return (
        {
            "schema_version": BODY_MOTION_TRACK_SCHEMA_VERSION,
            "model_id": model_id,
            "profile_id": profile_id,
            "profile_revision": revision,
            "profile_source_hash": _required_string(
                semantic_profile.get("source_hash"), "profile_source_hash"
            ),
            "source_schema": features.source_schema,
            "source_start_frame": features.source_start_frame,
            "fps": features.fps,
            "frame_count": features.frame_count,
            "channels": channels,
        },
        axis_diagnostics,
    )


def _resolve_model_mapping(model_id: Any) -> dict[str, Any]:
    if not isinstance(model_id, str) or not model_id.strip():
        raise ArdyMotionError("ardy_profile_model_id_invalid")
    raw = get_model_ardy_body_mapping(model_id.strip())
    if not raw:
        return {
            "axis_scales": {},
            "head_body_coupling": {"body_pitch_from_head_pitch": 0.0},
        }
    if raw.get("schema_version") != ARDY_LIVE2D_MAPPING_SCHEMA:
        raise ArdyMotionError("ardy_model_mapping_schema_invalid")
    raw_scales = raw.get("axis_scales")
    raw_coupling = raw.get("head_body_coupling")
    if not isinstance(raw_scales, Mapping) or not isinstance(raw_coupling, Mapping):
        raise ArdyMotionError("ardy_model_mapping_invalid")
    scales: dict[str, float] = {}
    for axis_id, value in raw_scales.items():
        if axis_id not in BODY_FEATURE_AXIS_IDS:
            raise ArdyMotionError("ardy_model_mapping_axis_invalid")
        scale = _finite_number(value, "model_mapping_axis_scale")
        if not 0.0 <= scale <= 3.0:
            raise ArdyMotionError("ardy_model_mapping_axis_scale_invalid")
        scales[axis_id] = scale
    coupling = _finite_number(
        raw_coupling.get("body_pitch_from_head_pitch", 0.0),
        "model_mapping_head_body_coupling",
    )
    if not -1.0 <= coupling <= 1.0:
        raise ArdyMotionError("ardy_model_mapping_head_body_coupling_invalid")
    return {
        "axis_scales": scales,
        "head_body_coupling": {
            "body_pitch_from_head_pitch": coupling,
        },
    }


def _mapped_axis_angles(
    features: BodyMotionFeatureTrack,
    axis_id: str,
    model_mapping: Mapping[str, Any],
) -> tuple[float, ...]:
    scale = model_mapping["axis_scales"].get(axis_id, 1.0)
    values = features.values_degrees[axis_id]
    if len(values) != features.frame_count or any(
        not math.isfinite(value) for value in values
    ):
        raise ArdyMotionError(f"ardy_body_motion_feature_{axis_id}_invalid")
    if axis_id == "body_pitch":
        coupling = model_mapping["head_body_coupling"][
            "body_pitch_from_head_pitch"
        ]
        head_pitch = features.values_degrees.get(
            "head_pitch", (0.0,) * len(values)
        )
        if len(head_pitch) != features.frame_count or any(
            not math.isfinite(value) for value in head_pitch
        ):
            raise ArdyMotionError("ardy_body_motion_feature_head_pitch_invalid")
        return tuple(
            (body + head * coupling) * scale
            for body, head in zip(values, head_pitch, strict=True)
        )
    return tuple(value * scale for value in values)


def resolve_body_axis_bindings(
    semantic_profile: Mapping[str, Any],
) -> dict[str, ResolvedBodyAxis]:
    axes = semantic_profile.get("axes")
    if not isinstance(axes, list):
        raise ArdyMotionError("ardy_profile_axes_invalid")
    axes_by_id = {
        axis.get("id"): axis
        for axis in axes
        if isinstance(axis, Mapping) and isinstance(axis.get("id"), str)
    }
    resolved: dict[str, ResolvedBodyAxis] = {}
    for axis_id in BODY_FEATURE_ROTATIONS:
        axis = axes_by_id.get(axis_id)
        bindings = _resolve_axis_bindings(axis, axis_id)
        if isinstance(axis, Mapping) and bindings:
            resolved[axis_id] = (axis, bindings)
    return resolved


def _resolve_axis_bindings(
    raw_axis: Any,
    axis_id: str,
) -> list[dict[str, Any]]:
    if not isinstance(raw_axis, Mapping):
        return []
    if raw_axis.get("control_role") not in {"primary", "hint"}:
        return []
    value_range = _pair(raw_axis.get("value_range"), f"{axis_id}_value_range")
    neutral = _finite_number(raw_axis.get("neutral"), f"{axis_id}_neutral")
    if not value_range[0] <= neutral <= value_range[1]:
        raise ArdyMotionError(f"ardy_profile_{axis_id}_neutral_invalid")
    raw_bindings = raw_axis.get("parameter_bindings")
    if not isinstance(raw_bindings, list):
        return []
    bindings: list[dict[str, Any]] = []
    for raw_binding in raw_bindings:
        if not isinstance(raw_binding, Mapping):
            continue
        parameter_id = raw_binding.get("parameter_id")
        if not isinstance(parameter_id, str) or not parameter_id.strip():
            continue
        input_range = _pair(
            raw_binding.get("input_range"),
            f"{axis_id}_binding_input_range",
        )
        output_range = _pair(
            raw_binding.get("output_range"),
            f"{axis_id}_binding_output_range",
        )
        if (
            input_range[0] == input_range[1]
            or not input_range[0] <= neutral <= input_range[1]
        ):
            raise ArdyMotionError(f"ardy_profile_{axis_id}_binding_range_invalid")
        invert = raw_binding.get("invert")
        if not isinstance(invert, bool):
            raise ArdyMotionError(f"ardy_profile_{axis_id}_binding_invert_invalid")
        weight = _finite_number(
            raw_binding.get("default_weight"),
            f"{axis_id}_binding_weight",
        )
        if not 0 <= weight <= 1:
            raise ArdyMotionError(f"ardy_profile_{axis_id}_binding_weight_invalid")
        if weight == 0:
            continue
        bindings.append(
            {
                "parameter_id": parameter_id.strip(),
                "input_range": input_range,
                "output_range": output_range,
                "invert": invert,
                "weight": weight,
            }
        )
    return bindings


def _angle_to_axis_value(
    axis: Mapping[str, Any],
    angle_degrees: float,
    angle_mapping_scale: float,
) -> tuple[float, bool]:
    value_range = _pair(axis.get("value_range"), "axis_value_range")
    neutral = _finite_number(axis.get("neutral"), "axis_neutral")
    scaled_angle = angle_degrees * angle_mapping_scale
    bounded_angle = max(
        -BODY_AXIS_REFERENCE_DEGREES,
        min(BODY_AXIS_REFERENCE_DEGREES, scaled_angle),
    )
    span = value_range[1] - neutral if bounded_angle >= 0 else neutral - value_range[0]
    value = max(
        value_range[0],
        min(value_range[1], neutral + (bounded_angle / BODY_AXIS_REFERENCE_DEGREES) * span),
    )
    return value, bounded_angle != scaled_angle


def _map_binding_target(
    binding: Mapping[str, Any],
    value: float,
) -> tuple[float, bool]:
    input_range = binding["input_range"]
    output_range = binding["output_range"]
    bounded_value = max(input_range[0], min(input_range[1], value))
    ratio = (bounded_value - input_range[0]) / (input_range[1] - input_range[0])
    if binding["invert"]:
        ratio = 1.0 - ratio
    target = output_range[0] + (output_range[1] - output_range[0]) * ratio
    if not math.isfinite(target):
        raise ArdyMotionError("ardy_retarget_target_non_finite")
    return target, bounded_value != value


def _pair(value: Any, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ArdyMotionError(f"ardy_profile_{name}_invalid")
    lower = _finite_number(value[0], name)
    upper = _finite_number(value[1], name)
    if lower >= upper:
        raise ArdyMotionError(f"ardy_profile_{name}_invalid")
    return lower, upper


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArdyMotionError(f"ardy_profile_{name}_invalid")
    normalized = float(value)
    if not math.isfinite(normalized):
        raise ArdyMotionError(f"ardy_profile_{name}_invalid")
    return normalized


def _required_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArdyMotionError(f"ardy_profile_{name}_invalid")
    return value.strip()
