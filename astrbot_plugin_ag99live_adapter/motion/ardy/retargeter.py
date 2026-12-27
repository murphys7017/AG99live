from __future__ import annotations

import math
from typing import Any, Mapping

from ...protocol.schema_versions import BODY_MOTION_TRACK_SCHEMA_VERSION
from .normalizer import (
    BODY_MOTION_FEATURE_SCHEMA,
    BodyMotionFeatureTrack,
    normalize_ardy_chunk,
)
from .service_client import (
    ARDY_CHUNK_SCHEMA,
    ARDY_FPS,
    ARDY_FRAME_COUNT,
    ArdyMotionError,
    ValidatedArdyChunk,
)


# Initial preview scale only; Mk6 direction and amplitude still need visual calibration.
BODY_AXIS_REFERENCE_DEGREES = 45.0


def retarget_ardy_chunk(
    chunk: ValidatedArdyChunk,
    semantic_profile: Mapping[str, Any],
) -> dict[str, Any]:
    return retarget_body_motion_features(
        normalize_ardy_chunk(chunk),
        semantic_profile,
    )


def retarget_body_motion_features(
    features: BodyMotionFeatureTrack,
    semantic_profile: Mapping[str, Any],
) -> dict[str, Any]:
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

    axes = semantic_profile.get("axes")
    if not isinstance(axes, list):
        raise ArdyMotionError("ardy_profile_axes_invalid")
    axes_by_id = {
        axis.get("id"): axis
        for axis in axes
        if isinstance(axis, Mapping) and isinstance(axis.get("id"), str)
    }
    profile_channels = {
        axis_id: bindings
        for axis_id in features.values_degrees
        if (bindings := _resolve_axis_bindings(axes_by_id.get(axis_id), axis_id))
    }
    if not profile_channels:
        raise ArdyMotionError("ardy_profile_has_no_supported_body_axes")

    channels: list[dict[str, Any]] = []
    used_parameter_ids: set[str] = set()
    for axis_id, bindings in profile_channels.items():
        axis = axes_by_id[axis_id]
        angles = features.values_degrees[axis_id]
        if (
            len(angles) != features.frame_count
            or any(not math.isfinite(angle) for angle in angles)
        ):
            raise ArdyMotionError(f"ardy_body_motion_feature_{axis_id}_invalid")
        for binding in bindings:
            parameter_id = binding["parameter_id"]
            if parameter_id in used_parameter_ids:
                raise ArdyMotionError("ardy_profile_parameter_binding_duplicate")
            used_parameter_ids.add(parameter_id)
            channels.append(
                {
                    "axis_id": axis_id,
                    "parameter_id": parameter_id,
                    "weight": binding["weight"],
                    "values": [
                        _map_binding_target(
                            binding,
                            _angle_to_axis_value(axis, angle),
                        )
                        for angle in angles
                    ],
                }
            )

    return {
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
    }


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


def _angle_to_axis_value(axis: Mapping[str, Any], angle_degrees: float) -> float:
    value_range = _pair(axis.get("value_range"), "axis_value_range")
    neutral = _finite_number(axis.get("neutral"), "axis_neutral")
    bounded_angle = max(
        -BODY_AXIS_REFERENCE_DEGREES,
        min(BODY_AXIS_REFERENCE_DEGREES, angle_degrees),
    )
    span = value_range[1] - neutral if bounded_angle >= 0 else neutral - value_range[0]
    return max(
        value_range[0],
        min(
            value_range[1],
            neutral + (bounded_angle / BODY_AXIS_REFERENCE_DEGREES) * span,
        ),
    )


def _map_binding_target(
    binding: Mapping[str, Any],
    value: float,
) -> float:
    input_range = binding["input_range"]
    output_range = binding["output_range"]
    bounded_value = max(input_range[0], min(input_range[1], value))
    ratio = (bounded_value - input_range[0]) / (input_range[1] - input_range[0])
    if binding["invert"]:
        ratio = 1.0 - ratio
    target = output_range[0] + (output_range[1] - output_range[0]) * ratio
    if not math.isfinite(target):
        raise ArdyMotionError("ardy_retarget_target_non_finite")
    return target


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
