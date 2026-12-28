from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from .normalizer import normalize_ardy_chunk
from .retargeter import (
    ResolvedBodyAxis,
    resolve_body_axis_bindings,
    retarget_ardy_chunk,
    retarget_body_motion_features_with_diagnostics,
)
from .service_client import (
    ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
    ArdyMotionError,
    ArdyMotionSettings,
    ValidatedArdyChunk,
)


class ArdyMotionClient(Protocol):
    async def generate_one(
        self,
        prompt: str,
        settings: ArdyMotionSettings,
        *,
        request_id: str,
        isolated: bool = False,
    ) -> ValidatedArdyChunk: ...


_BIDIRECTIONAL_CAPABILITIES = (
    ("head_pitch", "nod"),
    ("head_yaw", "shake head"),
    ("body_yaw", "turn the upper body left and right"),
    ("head_roll", "tilt head from side to side"),
    ("body_pitch", "rock the upper body forward and back"),
    ("body_roll", "sway the upper body from side to side"),
)


def resolve_body_capabilities(profile: Mapping[str, Any]) -> list[str]:
    if profile.get("status") == "stale":
        return []
    resolved = resolve_body_axis_bindings(profile)
    return [
        description
        for axis_id, description in _BIDIRECTIONAL_CAPABILITIES
        if _axis_has_two_sided_range(resolved.get(axis_id))
    ]


async def generate_body_track(
    client: ArdyMotionClient,
    prompt: str,
    settings: ArdyMotionSettings,
    profile: Mapping[str, Any],
    *,
    request_id: str,
) -> dict[str, Any]:
    _validate_profile_identity(profile)
    if not resolve_body_axis_bindings(profile):
        raise ArdyMotionError("ardy_profile_has_no_supported_body_axes")
    chunk = await client.generate_one(
        prompt,
        settings,
        request_id=request_id,
        isolated=True,
    )
    return retarget_ardy_chunk(
        chunk,
        profile,
        angle_mapping_scale=settings.angle_mapping_scale,
    )


def inspect_body_motion_chunk(
    chunk: ValidatedArdyChunk,
    profile: Mapping[str, Any],
    *,
    angle_mapping_scale: float = ARDY_ANGLE_MAPPING_SCALE_DEFAULT,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_profile_identity(profile)
    features = normalize_ardy_chunk(chunk)
    track, axes = retarget_body_motion_features_with_diagnostics(
        features,
        profile,
        angle_mapping_scale=angle_mapping_scale,
    )
    diagnostics = {
        "profile": {
            "model_id": track["model_id"],
            "profile_id": track["profile_id"],
            "revision": track["profile_revision"],
            "source_hash": track["profile_source_hash"],
        },
        "source_schema": track["source_schema"],
        "source_start_frame": track["source_start_frame"],
        "fps": track["fps"],
        "frame_count": track["frame_count"],
        "spine_segments": {
            joint_name: {
                axis: {
                    "first_value_degrees": values[0],
                    "peak_frame_index": max(
                        range(len(values)), key=lambda index: abs(values[index])
                    ),
                    "peak_degrees": max(values, key=abs),
                }
                for axis, values in axes.items()
            }
            for joint_name, axes in features.spine_segment_values_degrees.items()
        },
        "axes": axes,
    }
    return track, diagnostics


def _axis_has_two_sided_range(axis: ResolvedBodyAxis | None) -> bool:
    if axis is None:
        return False
    definition, bindings = axis
    value_range = definition.get("value_range")
    neutral = definition.get("neutral")
    if (
        not isinstance(value_range, (list, tuple))
        or len(value_range) != 2
        or not isinstance(neutral, (int, float))
        or not value_range[0] < neutral < value_range[1]
    ):
        return False
    for binding in bindings:
        input_range = binding["input_range"]
        output_range = binding["output_range"]
        neutral_ratio = (neutral - input_range[0]) / (
            input_range[1] - input_range[0]
        )
        if binding["invert"]:
            neutral_ratio = 1.0 - neutral_ratio
        neutral_target = output_range[0] + (
            output_range[1] - output_range[0]
        ) * neutral_ratio
        if output_range[0] < neutral_target < output_range[1]:
            return True
    return False


def _validate_profile_identity(profile: Mapping[str, Any]) -> None:
    for field, reason in (
        ("model_id", "profile_model_id"),
        ("profile_id", "profile_id"),
        ("source_hash", "profile_source_hash"),
    ):
        value = profile.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ArdyMotionError(f"ardy_{reason}_invalid")
    revision = profile.get("revision")
    if type(revision) is not int or revision <= 0:
        raise ArdyMotionError("ardy_profile_revision_invalid")
    if profile.get("status") == "stale":
        raise ArdyMotionError("ardy_profile_stale")
