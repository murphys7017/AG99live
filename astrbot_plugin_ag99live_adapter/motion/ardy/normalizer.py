from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from .service_client import (
    ARDY_FPS,
    CORE27_JOINT_NAMES,
    ArdyMotionError,
    ValidatedArdyChunk,
)

BODY_MOTION_FEATURE_SCHEMA = "ag99.body_motion_features.v2"
BODY_FEATURE_ROTATIONS = {
    "head_yaw": ("Head", "y", -1.0),
    "head_pitch": ("Head", "x", -1.0),
    "head_roll": ("Head", "z", 1.0),
    "body_yaw": ("Spine3", "y", -1.0),
    "body_pitch": ("Spine3", "x", -1.0),
    "body_roll": ("Spine3", "z", 1.0),
}
CORE27_PARENT_BY_NAME = {
    "Hips": None,
    "Spine": "Hips",
    "Spine1": "Spine",
    "Spine2": "Spine1",
    "Spine3": "Spine2",
    "Neck": "Spine3",
    "Head": "Neck",
    "RightShoulder": "Spine3",
    "RightArm": "RightShoulder",
    "RightForeArm": "RightArm",
    "RightHand": "RightForeArm",
    "RightHandEnd": "RightHand",
    "RightHandThumb1": "RightHand",
    "LeftShoulder": "Spine3",
    "LeftArm": "LeftShoulder",
    "LeftForeArm": "LeftArm",
    "LeftHand": "LeftForeArm",
    "LeftHandEnd": "LeftHand",
    "LeftHandThumb1": "LeftHand",
    "RightUpLeg": "Hips",
    "RightLeg": "RightUpLeg",
    "RightFoot": "RightLeg",
    "RightToeBase": "RightFoot",
    "LeftUpLeg": "Hips",
    "LeftLeg": "LeftUpLeg",
    "LeftFoot": "LeftLeg",
    "LeftToeBase": "LeftFoot",
}
BODY_SPINE_JOINT_NAMES = ("Spine", "Spine1", "Spine2", "Spine3")


@dataclass(frozen=True)
class BodyMotionFeatureTrack:
    schema_version: str
    source_schema: str
    source_start_frame: int
    fps: int
    frame_count: int
    values_degrees: Mapping[str, tuple[float, ...]]
    spine_segment_values_degrees: Mapping[
        str, Mapping[str, tuple[float, ...]]
    ]


def normalize_ardy_chunk(record: ValidatedArdyChunk) -> BodyMotionFeatureTrack:
    """Project the Core27 window already validated against the service handshake."""
    joint_index = {
        name: index for index, name in enumerate(record["joint_names"])
    }
    rotations = record["local_rotations"]
    head_relative_rotations: list[tuple[tuple[float, ...], ...]] = []
    body_rotations: list[tuple[tuple[float, ...], ...]] = []
    local_rotations_by_frame: list[
        dict[str, tuple[tuple[float, ...], ...]]
    ] = []
    spine_segment_values: dict[str, dict[str, list[float]]] = {
        joint_name: {"yaw": [], "pitch": [], "roll": []}
        for joint_name in BODY_SPINE_JOINT_NAMES
    }
    for frame_index in range(record["frame_count"]):
        local = _read_local_rotations(
            rotations,
            frame_index=frame_index,
            joint_index=joint_index,
        )
        local_rotations_by_frame.append(local)
        world = _resolve_world_rotations(local)
        body_rotation = world["Spine3"]
        body_rotations.append(body_rotation)
        head_relative_rotations.append(
            _multiply(_transpose(body_rotation), world["Head"])
        )

    body_reference = body_rotations[0]
    head_reference = head_relative_rotations[0]
    values_by_feature = {feature: [] for feature in BODY_FEATURE_ROTATIONS}
    for frame_index in range(record["frame_count"]):
        for joint_name in BODY_SPINE_JOINT_NAMES:
            relative_spine = _relative_rotation(
                local_rotations_by_frame[0][joint_name],
                local_rotations_by_frame[frame_index][joint_name],
            )
            components = _matrix_to_euler_zxy(relative_spine)
            for component in ("y", "x", "z"):
                spine_segment_values[joint_name][
                    {"y": "yaw", "x": "pitch", "z": "roll"}[component]
                ].append(components[component])

        relative_head = _multiply(
            _transpose(head_reference),
            head_relative_rotations[frame_index],
        )
        relative_body = _relative_rotation(
            body_reference,
            body_rotations[frame_index],
        )
        for feature_id, (joint_name, component, sign) in BODY_FEATURE_ROTATIONS.items():
            rotation = relative_head if joint_name == "Head" else relative_body
            value = _matrix_to_euler_zxy(rotation)[component] * sign
            if not math.isfinite(value):
                raise ArdyMotionError("ardy_body_motion_feature_non_finite")
            values_by_feature[feature_id].append(value)

    return BodyMotionFeatureTrack(
        schema_version=BODY_MOTION_FEATURE_SCHEMA,
        source_schema=record["schema_version"],
        source_start_frame=record["start_frame"],
        fps=ARDY_FPS,
        frame_count=record["frame_count"],
        values_degrees={
            feature_id: tuple(values)
            for feature_id, values in values_by_feature.items()
        },
        spine_segment_values_degrees={
            joint_name: {
                axis: tuple(values)
                for axis, values in axes.items()
            }
            for joint_name, axes in spine_segment_values.items()
        },
    )


def _resolve_world_rotations(
    local: Mapping[str, tuple[tuple[float, ...], ...]],
) -> dict[str, tuple[tuple[float, ...], ...]]:
    world: dict[str, tuple[tuple[float, ...], ...]] = {}
    for joint_name in CORE27_JOINT_NAMES:
        parent_name = CORE27_PARENT_BY_NAME[joint_name]
        world[joint_name] = (
            local[joint_name]
            if parent_name is None
            else _multiply(world[parent_name], local[joint_name])
        )
    return world


def _read_local_rotations(
    flattened: list[float],
    *,
    frame_index: int,
    joint_index: Mapping[str, int],
) -> dict[str, tuple[tuple[float, ...], ...]]:
    frame_offset = frame_index * len(CORE27_JOINT_NAMES) * 9
    local: dict[str, tuple[tuple[float, ...], ...]] = {}
    for joint_name in CORE27_JOINT_NAMES:
        offset = frame_offset + joint_index[joint_name] * 9
        local[joint_name] = tuple(
            tuple(float(flattened[offset + row * 3 + column]) for column in range(3))
            for row in range(3)
        )
    return local


def _relative_rotation(
    reference: tuple[tuple[float, ...], ...],
    current: tuple[tuple[float, ...], ...],
) -> tuple[tuple[float, ...], ...]:
    return _multiply(_transpose(reference), current)


def _matrix_to_euler_zxy(
    matrix: tuple[tuple[float, ...], ...],
) -> dict[str, float]:
    values = tuple(value for row in matrix for value in row)
    sine_x = max(-1.0, min(1.0, values[7]))
    x = math.asin(sine_x)
    if abs(sine_x) < 0.999999:
        y = math.atan2(-values[6], values[8])
        z = math.atan2(-values[1], values[4])
    else:
        y = math.atan2(values[2], values[0])
        z = 0.0
    radians_to_degrees = 180.0 / math.pi
    return {
        "x": x * radians_to_degrees,
        "y": y * radians_to_degrees,
        "z": z * radians_to_degrees,
    }


def _multiply(
    left: tuple[tuple[float, ...], ...],
    right: tuple[tuple[float, ...], ...],
) -> tuple[tuple[float, ...], ...]:
    return tuple(
        tuple(
            sum(left[row][index] * right[index][column] for index in range(3))
            for column in range(3)
        )
        for row in range(3)
    )


def _transpose(
    matrix: tuple[tuple[float, ...], ...],
) -> tuple[tuple[float, ...], ...]:
    return tuple(
        tuple(matrix[column][row] for column in range(3))
        for row in range(3)
    )
